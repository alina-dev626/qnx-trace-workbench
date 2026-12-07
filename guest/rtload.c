/*
 * rtload.c — a small multi-threaded real-time load for QNX 8.0.
 *
 * Purpose: give QNX Trace Workbench something interesting to trace.  Three
 * threads run at different priorities and policies, using QNX-specific
 * facilities:
 *
 *   worker  (SCHED_FIFO, prio 20) — waits on a semaphore, then burns a
 *             fixed amount of CPU.  Its THSEM / THREADY / THRUNNING
 *             transitions are the trace's main story.
 *   logger  (SCHED_RR, prio 10)   — wakes every period and posts the
 *             semaphore, so the worker runs once per period.
 *   monitor (SCHED_FIFO, prio 30) — prints progress every 500 ms.
 *
 * Burst start/end are marked in the trace with trace_logi() user events
 * (codes _NTO_TRACE_USERFIRST+1 / +2), so the trace shows exactly when
 * the application thought it was working.  Timing uses ClockCycles()
 * against the syspage cycles-per-second, the QNX-idiomatic precise clock.
 *
 * --inversion mode: the logger holds a plain mutex (no priority
 * inheritance) for 50 ms while the worker needs it.  That is a textbook
 * priority inversion: the high-priority worker blocks on a mutex held by
 * the low-priority logger.  Trace Workbench's inversion check is meant
 * to find exactly this.
 *
 * Build (needs QNX SDP 8.0):
 *     source ~/qnx800/qnxsdp-env.sh
 *     qcc -Vgcc_ntox86_64 -o rtload rtload.c
 * Run on the QNX target (as root):
 *     ./rtload [-d seconds] [-w work_us] [-p period_ms] [--inversion]
 *
 * STATUS: written from the QNX 8.0 docs, NOT YET COMPILED — the SDP
 * install on this host is blocked on myQNX credentials (see README.md).
 * Do not treat this file as verified until qcc has built it.
 */

#include <errno.h>
#include <pthread.h>
#include <semaphore.h>
#include <sched.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include <sys/neutrino.h>
#include <sys/syspage.h>
#include <sys/trace.h>

#define EV_BURST_START (_NTO_TRACE_USERFIRST + 1)
#define EV_BURST_END   (_NTO_TRACE_USERFIRST + 2)

static volatile int g_stop = 0;
static sem_t g_sem;
static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;
static bool g_inversion = false;
static unsigned g_work_us = 2000;    /* CPU burn per worker iteration */
static unsigned g_period_ms = 10;    /* logger period */
static unsigned g_duration_s = 10;   /* total run time */

static uint64_t g_cps;               /* cycles per second, from syspage */
static volatile unsigned long g_worker_iters = 0;
static volatile unsigned long g_logger_posts = 0;
static volatile uint64_t g_worker_burn_cycles = 0;

/* Busy-loop for ~us microseconds, measured with ClockCycles(). */
static void burn_us(unsigned us)
{
    uint64_t start = ClockCycles();
    uint64_t target = (uint64_t)us * g_cps / 1000000u;
    while (ClockCycles() - start < target) {
        /* spin */
    }
}

static void sleep_ms(unsigned ms)
{
    struct timespec ts;
    ts.tv_sec = ms / 1000;
    ts.tv_nsec = (ms % 1000) * 1000000L;
    while (nanosleep(&ts, &ts) == -1 && errno == EINTR) {
        /* retry with the remaining time */
    }
}

static void *worker_thread(void *arg)
{
    (void)arg;
    while (!g_stop) {
        if (sem_wait(&g_sem) != 0) {
            if (errno == EINTR)
                continue;
            break;
        }
        if (g_stop)
            break;
        unsigned long it = ++g_worker_iters;
        uint64_t t0 = ClockCycles();
        trace_logi(EV_BURST_START, (unsigned)it, 0);
        if (g_inversion) {
            pthread_mutex_lock(&g_lock);
            burn_us(g_work_us);
            pthread_mutex_unlock(&g_lock);
        } else {
            burn_us(g_work_us);
        }
        trace_logi(EV_BURST_END, (unsigned)it, g_work_us);
        g_worker_burn_cycles += ClockCycles() - t0;
    }
    return NULL;
}

static void *logger_thread(void *arg)
{
    (void)arg;
    while (!g_stop) {
        sleep_ms(g_period_ms);
        if (g_stop)
            break;
        if (g_inversion) {
            /* Classic priority inversion: wake the worker WHILE holding
               the lock, so it blocks on the mutex (THMUTEX) for the whole
               50 ms burn.  (Locking, burning and unlocking BEFORE the
               sem_post would release the mutex before the worker ever
               tries to take it, so no contention would occur at all.) */
            pthread_mutex_lock(&g_lock);
            sem_post(&g_sem);
            ++g_logger_posts;
            burn_us(50000);
            pthread_mutex_unlock(&g_lock);
            continue;
        }
        sem_post(&g_sem);
        ++g_logger_posts;
    }
    return NULL;
}

static void *monitor_thread(void *arg)
{
    (void)arg;
    while (!g_stop) {
        sleep_ms(500);
        printf("[rtload] worker iters=%lu logger posts=%lu elapsed burn=%.1f ms\n",
               g_worker_iters, g_logger_posts,
               (double)g_worker_burn_cycles / g_cps * 1000.0);
        fflush(stdout);
    }
    return NULL;
}

static int start_thread(pthread_t *tid, void *(*fn)(void *),
                        int policy, int priority, const char *name)
{
    pthread_attr_t attr;
    struct sched_param param;
    int rc;

    pthread_attr_init(&attr);
    pthread_attr_setschedpolicy(&attr, policy);
    param.sched_priority = priority;
    pthread_attr_setschedparam(&attr, &param);
    /* Explicit scheduling: without this the thread inherits the creator's
       policy/priority and the priorities above would silently not apply. */
    pthread_attr_setinheritsched(&attr, PTHREAD_EXPLICIT_SCHED);
    rc = pthread_create(tid, &attr, fn, NULL);
    pthread_attr_destroy(&attr);
    if (rc != 0) {
        fprintf(stderr, "pthread_create(%s): %s\n", name, strerror(rc));
        return -1;
    }
    return 0;
}

static void usage(const char *prog)
{
    fprintf(stderr,
        "usage: %s [-d seconds] [-w work_us] [-p period_ms] [--inversion]\n"
        "  -d  total run time in seconds (default 10)\n"
        "  -w  CPU burn per worker iteration in microseconds (default 2000)\n"
        "  -p  logger period in milliseconds (default 10)\n"
        "  --inversion  demonstrate a priority inversion (mutex, no inheritance)\n",
        prog);
}

int main(int argc, char **argv)
{
    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--inversion") == 0) {
            g_inversion = true;
        } else if (strcmp(argv[i], "-d") == 0 && i + 1 < argc) {
            g_duration_s = (unsigned)atoi(argv[++i]);
        } else if (strcmp(argv[i], "-w") == 0 && i + 1 < argc) {
            g_work_us = (unsigned)atoi(argv[++i]);
        } else if (strcmp(argv[i], "-p") == 0 && i + 1 < argc) {
            g_period_ms = (unsigned)atoi(argv[++i]);
        } else {
            usage(argv[0]);
            return 1;
        }
    }

    g_cps = SYSPAGE_ENTRY(qtime)->cycles_per_sec;
    if (g_cps == 0) {
        fprintf(stderr, "cannot read cycles_per_sec from syspage\n");
        return 1;
    }

    sem_init(&g_sem, 0, 0);

    printf("rtload: duration=%us work=%uus period=%ums inversion=%s cps=%llu\n",
           g_duration_s, g_work_us, g_period_ms,
           g_inversion ? "on" : "off",
           (unsigned long long)g_cps);
    fflush(stdout);

    pthread_t worker, logger, monitor;
    if (start_thread(&worker, worker_thread, SCHED_FIFO, 20, "worker") != 0)
        return 1;
    if (start_thread(&logger, logger_thread, SCHED_RR, 10, "logger") != 0)
        return 1;
    if (start_thread(&monitor, monitor_thread, SCHED_FIFO, 30, "monitor") != 0)
        return 1;

    sleep(g_duration_s);
    g_stop = 1;
    /* Wake the worker if it is parked on the semaphore. */
    sem_post(&g_sem);
    sem_post(&g_sem);

    pthread_join(worker, NULL);
    pthread_join(logger, NULL);
    pthread_join(monitor, NULL);

    printf("rtload done: worker iters=%lu logger posts=%lu "
           "total burn=%.1f ms\n",
           g_worker_iters, g_logger_posts,
           (double)g_worker_burn_cycles / g_cps * 1000.0);
    return 0;
}
