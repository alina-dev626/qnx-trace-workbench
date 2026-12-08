# QNX Trace Workbench

One command to build a QNX 8.0 image, boot it in QEMU, run a real-time
demo load on it, capture a kernel trace, and get back an HTML timeline
plus a per-thread CPU report — with a check for priority inversions.

Built for the [QNX Global Hackathon 2026](https://qnx.devpost.com), category
**Developer Tooling & Host Tools**.

## Why QNX

Everything here only works because the target is QNX:

- The demo load (`guest/rtload.c`) uses QNX real-time scheduling —
  `SCHED_FIFO`/`SCHED_RR` priorities set with `pthread_attr_setschedparam`
  and `PTHREAD_EXPLICIT_SCHED` — plus `ClockCycles()` for cycle-accurate
  busy work and `trace_logi()` user markers in the kernel trace.
- The image is built with `mkqnximage` and cross-compiled with `qcc`.
- The trace comes from the instrumented QNX kernel via `tracelogger`
  (wide mode, so every thread event carries its priority and policy).
  A generic Linux `perf` trace cannot give you this per-thread
  priority/policy view, and a microkernel's priority scheduling is
  exactly what the inversion check reasons about.

## What is in this repo

| Path | What it is | Status |
| --- | --- | --- |
| `host/traceworkbench.py` | Trace analyzer: parses `traceprinter` text, builds per-thread timelines, per-process CPU share, flags likely priority inversions, writes a self-contained HTML timeline + JSON summary. Stdlib only. | **Tested** — 19 unit tests pass (see below). |
| `host/run_workbench.sh` | End-to-end driver: compile `rtload` → build image → boot QEMU → capture trace → report. | **Tested end to end** — clean and `--inversion` runs both exit 0 and produce `~/traces/report.html`. |
| `guest/rtload.c` | Multi-threaded real-time demo load (worker/logger/monitor, optional `--inversion` mode). | **Compiled with `qcc` and run on QNX 8.0 in QEMU** — 897 iters / 10 s clean, 164 iters / 10 s in inversion mode. |
| `qemu/build-image.sh`, `qemu/run.sh`, `qemu/setup-ssh.sh` | Image build, QEMU launch (user networking, SSH on host port 2222), guest sshd fix. Adapted from the tutorial below; `-m 512M` for low-memory hosts. | **Tested** — image builds, QNX 8.0 boots, SSH works (key `~/.ssh/id_ed25519`, `-o IdentitiesOnly=yes`). |
| `host/tests/` | Tests + fixtures, including the tutorial's verbatim trace lines and a deterministic synthetic trace with a known 5 ms inversion. | **Passing**. |

## Status (2026-12-07)

- [x] myQNX account + QNX Everywhere license (SDP 8.0, non-commercial) — deployed.
- [x] SDP 8.0 installed (`~/qnx800`, baseline `com.qnx.qnx800`
  8.0.0.00141T202311271501L); `qcc`, `mkqnximage`, `traceprinter` all work.
  Note: the Software Center stores its license file under
  `/root/.qnx/license/`; `qcc` looks in `$HOME/.qnx/license/`, so copy the
  license directory there or `qcc` fails with "no valid license".
- [x] Host analyzer + tests — done, 19/19 passing.
- [x] Demo load compiled and run on QNX 8.0 in QEMU; image builds with
  `mkqnximage`; QEMU boots (TCG, `-m 512M`, user networking, SSH on host
  port 2222); `tracelogger` captures and `traceprinter` decodes.
- [x] End-to-end driver verified: `./host/run_workbench.sh` and
  `./host/run_workbench.sh --inversion` both exit 0 and produce
  `~/traces/report.html` + `report.json`.
- [x] Priority-inversion demo verified: in `--inversion` mode the top
  finding is the designed one — the prio-20 worker blocked on the mutex
  (THMUTEX) while the prio-10 logger holds it and burns 50 ms — while a
  clean run's largest inversion is ~2.6 ms of scheduling noise. The
  measured overlap varies run to run (5–51 ms) with TCG timing and SSH
  activity; a console capture (no SSH) tends to give the larger value.
- [ ] Demo video, Devpost submission.

## Run it

```bash
# 1. Verify the tools (SDP 8.0 installed at ~/qnx800):
source ~/qnx800/qnxsdp-env.sh
which qcc mkqnximage traceprinter

# 2. One command does the rest:
./host/run_workbench.sh [--inversion] [--duration SECONDS]

# 3. Open ~/traces/report.html — timeline, CPU tables, inversion findings.
#    The raw trace text is ~/traces/rtload.txt, the summary ~/traces/report.json.
```

Just the analyzer, on an existing `traceprinter` file:

```bash
python3 host/traceworkbench.py trace.txt --html report.html --json report.json
# needs traceprinter output from a wide-mode capture:
#   tracelogger -w -s 3 -f /tmp/test.kev   (on the QNX target)
#   traceprinter -f test.kev > test.txt    (on the host, after sourcing qnxsdp-env.sh)
```

Run the tests:

```bash
cd host && python3 -m unittest discover -s tests -v
```

## How the analysis works

- **Parsing.** Each `traceprinter` line gives a timestamp in cycles, a CPU,
  an event class/name (`THREAD :THRUNNING`, …), `pid`/`tid`, and — in wide
  mode — `priority` and `policy`. Process names come from the multi-line
  `PROCCREATE_NAME` events. Header lines give `TRACE_CYCLES_PER_SEC`, which
  turns cycle deltas into seconds.
- **Timelines.** For each thread, consecutive events define intervals; the
  state of the first event holds until the next. Running / ready /
  blocked time is summed per thread and per process.
- **Priority inversions.** A thread is `THREADY` (runnable, waiting for a
  CPU) or `THMUTEX` (blocked on a mutex) while a strictly lower-priority
  thread is `THRUNNING` on the same CPU. Overlaps under 0.1 ms are
  preemption latency and are ignored (`--min-overlap-ms` changes this).
  Semaphore/condition waits (`THSEM`, `THCONDVAR`, …) are deliberately
  not counted — a thread parked on a semaphore is waiting for work, not
  delayed by priority. A `THMUTEX` overlap where the running thread has
  priority 0 (the idle thread) is also ignored: the CPU was simply idle.
  This is a scheduling-level check.

## Acknowledgements

The QEMU/SSH/trace steps follow the tutorial ["Run QNX 8.0 on Windows
with WSL2 and capture your first kernel trace"](https://dev.to/adedayoke/run-qnx-80-on-windows-with-wsl2-and-capture-your-first-kernel-trace-5ekg)
(steps 4–7 replayed by its author on fresh images). The analyzer, the demo
load, and the one-command driver are original work for this project.
Related work: [kevlint](https://github.com/Adedayoke/kevlint) checks traces
against timing rules; this workbench is the end-to-end capture-to-report
pipeline around it.

## License

MIT — see `LICENSE`.

## Muse invite code

Muse invite code: **CIOUW0** — both sides get 1 billion free tokens. New users redeem within 48 hours of joining in Settings.

I wrote about what Muse actually did for me in two weeks: [Hashnode](https://alinawrites.hashnode.dev/muse-is-not-a-chatbot-here-s-what-it-actually-did-for-me-in-two-weeks) · [Medium](https://medium.com/@c1714340392/muse-is-not-a-chatbot-heres-what-it-actually-did-for-me-in-two-weeks-784cf8590ca4)
