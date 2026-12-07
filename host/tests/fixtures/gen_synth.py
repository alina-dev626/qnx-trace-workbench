#!/usr/bin/env python3
"""Generate a deterministic synthetic traceprinter-format trace.

The schedule is hand-built (see the interval tables below) so the
expected per-thread CPU times and the one deliberate priority inversion
are known exactly.  The format mirrors the verbatim lines in the QNX
tutorial: ``t:0x... CPU:NN THREAD :STATE pid:N tid:N priority:N policy:N``.

Threads (100 ms span, 2 CPUs, cycles/sec 2648529944):
  A pid 100 tid 1 prio 20 FIFO, CPU 0: run 71 ms, ready 13 ms, blocked 16 ms
  B pid 100 tid 2 prio 10 RR,   CPU 1: run 38 ms, ready 13 ms, blocked 49 ms
     (except one 5 ms run on CPU 0 at 50-55 ms, while A is READY there:
      a deliberate priority inversion, overlap 5.0 ms)
  C pid 1   tid 1 prio 255 FIFO, CPU 1: run 12 ms, ready 0 ms, blocked 88 ms

Writes synth.txt and expected.json next to this script.
"""

import json
import os

CPS = 2648529944
HERE = os.path.dirname(os.path.abspath(__file__))


def cycles(ms):
    return round(ms * CPS / 1000)


def ev(t_ms, cpu, state, pid, tid, prio, policy):
    return ("t:0x%x CPU:%02d THREAD          :%-16s pid:%d tid:%d "
            "priority:%d policy:%d"
            % (cycles(t_ms), cpu, state, pid, tid, prio, policy))


def intervals(spec):
    """spec: list of (start_ms, state, cpu).  Returns event lines."""
    return spec


def main():
    # (start_ms, state, cpu) per thread; each state holds until the next event.
    a = [(0, "THRUNNING", 0), (8, "THSEM", 0), (10, "THREADY", 0),
         (11, "THRUNNING", 0), (19, "THSEM", 0), (21, "THREADY", 0),
         (22, "THRUNNING", 0), (30, "THSEM", 0), (32, "THREADY", 0),
         (33, "THRUNNING", 0), (41, "THSEM", 0), (43, "THREADY", 0),
         (44, "THRUNNING", 0), (50, "THREADY", 0), (55, "THRUNNING", 0),
         (63, "THSEM", 0), (65, "THREADY", 0), (66, "THRUNNING", 0),
         (74, "THSEM", 0), (76, "THREADY", 0), (77, "THRUNNING", 0),
         (85, "THSEM", 0), (87, "THREADY", 0), (88, "THRUNNING", 0),
         (96, "THSEM", 0), (98, "THREADY", 0), (99, "THRUNNING", 0)]
    b = [(0, "THRECEIVE", 1), (2, "THREADY", 1), (3, "THRUNNING", 1),
         (6, "THRECEIVE", 1), (10, "THREADY", 1), (11, "THRUNNING", 1),
         (14, "THRECEIVE", 1), (18, "THREADY", 1), (19, "THRUNNING", 1),
         (22, "THRECEIVE", 1), (26, "THREADY", 1), (27, "THRUNNING", 1),
         (30, "THRECEIVE", 1), (34, "THREADY", 1), (35, "THRUNNING", 1),
         (38, "THRECEIVE", 1), (42, "THREADY", 1), (43, "THRUNNING", 1),
         (46, "THRECEIVE", 1), (49, "THREADY", 1),
         (50, "THRUNNING", 0),  # inversion: runs on CPU 0 while A waits
         (55, "THRECEIVE", 1), (59, "THREADY", 1), (60, "THRUNNING", 1),
         (63, "THRECEIVE", 1), (67, "THREADY", 1), (68, "THRUNNING", 1),
         (71, "THRECEIVE", 1), (75, "THREADY", 1), (76, "THRUNNING", 1),
         (79, "THRECEIVE", 1), (83, "THREADY", 1), (84, "THRUNNING", 1),
         (87, "THRECEIVE", 1), (91, "THREADY", 1), (92, "THRUNNING", 1),
         (95, "THRECEIVE", 1), (99, "THREADY", 1)]
    c = [(0, "THRECEIVE", 1), (7, "THRUNNING", 1), (8, "THRECEIVE", 1),
         (15, "THRUNNING", 1), (16, "THRECEIVE", 1), (23, "THRUNNING", 1),
         (24, "THRECEIVE", 1), (31, "THRUNNING", 1), (32, "THRECEIVE", 1),
         (39, "THRUNNING", 1), (40, "THRECEIVE", 1), (47, "THRUNNING", 1),
         (48, "THRECEIVE", 1), (57, "THRUNNING", 1), (58, "THRECEIVE", 1),
         (64, "THRUNNING", 1), (65, "THRECEIVE", 1), (72, "THRUNNING", 1),
         (73, "THRECEIVE", 1), (80, "THRUNNING", 1), (81, "THRECEIVE", 1),
         (88, "THRUNNING", 1), (89, "THRECEIVE", 1), (96, "THRUNNING", 1),
         (97, "THRECEIVE", 1)]

    lines = [
        "  TRACE_CYCLES_PER_SEC:: %d" % CPS,
        " TRACE_TRACELOGGER_ARGS:: tracelogger -w -s 1 -f /tmp/synth.kev",
    ]
    all_events = []
    for (t_ms, state, cpu) in a:
        all_events.append((t_ms, ev(t_ms, cpu, state, 100, 1, 20, 1)))
    for (t_ms, state, cpu) in b:
        all_events.append((t_ms, ev(t_ms, cpu, state, 100, 2, 10, 2)))
    for (t_ms, state, cpu) in c:
        all_events.append((t_ms, ev(t_ms, cpu, state, 1, 1, 255, 1)))
    # Stable sort by time; ties keep thread order A, B, C.
    all_events.sort(key=lambda e: e[0])
    lines += [line for (_t, line) in all_events]
    # A final event at 100 ms closes the last intervals (trace end marker).
    lines.append(ev(100, 0, "THRECEIVE", 1, 1, 255, 1))
    lines.append("    pid:100")
    lines.append("    name:rtload")
    lines.append("    pid:1")
    lines.append("    name:procnto")
    lines.append("")

    with open(os.path.join(HERE, "synth.txt"), "w") as f:
        f.write("\n".join(lines))

    expected = {
        "span_s": 0.100,
        "threads": {
            "100/1": {"run_s": 0.071, "ready_s": 0.013, "blocked_s": 0.016},
            "100/2": {"run_s": 0.038, "ready_s": 0.013, "blocked_s": 0.049},
            "1/1": {"run_s": 0.012, "ready_s": 0.0, "blocked_s": 0.088},
        },
        "inversions": [
            {"ready_pid": 100, "ready_tid": 1, "ready_priority": 20,
             "run_pid": 100, "run_tid": 2, "run_priority": 10,
             "cpu": 0, "overlap_s": 0.005},
        ],
    }
    with open(os.path.join(HERE, "expected.json"), "w") as f:
        json.dump(expected, f, indent=1)
    print("wrote synth.txt + expected.json")


if __name__ == "__main__":
    main()
