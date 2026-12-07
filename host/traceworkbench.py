#!/usr/bin/env python3
"""QNX Trace Workbench — host-side trace analyzer.

Reads ``traceprinter`` text output (from a ``tracelogger -w`` capture on
QNX 8.0) and produces a per-thread CPU report plus a self-contained HTML
timeline.  Standard library only; no third-party dependencies.

Trace format (see the QNX 8.0 docs / the tutorial this project is based
on).  One event per line:

    t:0x128a4c0787 CPU:01 THREAD          :THSEM              pid:725013 tid:4 priority:10 policy:2

* ``t:0x...`` — timestamp in CPU cycles (hex).
* ``CPU:NN`` — the CPU that logged the event.
* class (``THREAD``, ``PROCCREATE_NAME``, ...) and event (``:THRUNNING``,
  ``:THREADY``, ``:THSEM``, ...).
* ``pid`` / ``tid`` — which process and thread.
* ``priority`` / ``policy`` — present only in wide mode (``tracelogger -w``).
  Priority is a number; higher means more urgent in QNX.  Policy 1 is
  SCHED_FIFO, 2 is SCHED_RR.

The file header carries ``TRACE_CYCLES_PER_SEC:: <rate>`` and
``TRACE_TRACELOGGER_ARGS:: ...`` lines.

Process/thread names come from multi-line name events: a line
``    pid:<pid>`` followed within two lines by ``    name:<name>``.

Usage:
    python3 traceworkbench.py trace.txt --html report.html [--json report.json]
"""

import argparse
import html
import json
import re
import sys
from collections import defaultdict

# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

EVENT_RE = re.compile(
    r"^t:0x([0-9a-fA-F]+)\s+CPU:(\d+)\s+(\S+)\s+:(\S+)(.*?)\s*$"
)
PID_RE = re.compile(r"\bpid:(\d+)")
TID_RE = re.compile(r"\btid:(\d+)")
PRIO_RE = re.compile(r"\bpriority:(\d+)")
POLICY_RE = re.compile(r"\bpolicy:(\d+)")
HEADER_RE = re.compile(r"^\s*(\S+)::\s*(.*?)\s*$")
NAME_PID_RE = re.compile(r"^\s+pid:(\d+)\s*$")
NAME_RE = re.compile(r"^\s+name:(.+?)\s*$")

# QNX scheduling policies (sched.h).  Unknown values are reported as-is.
POLICIES = {1: "SCHED_FIFO", 2: "SCHED_RR", 3: "SCHED_OTHER", 4: "SCHED_SPORADIC"}

RUNNING = "THRUNNING"
READY = "THREADY"
# States in which a thread is waiting and a lower-priority thread running
# is a priority inversion.  THREADY is the classic case (runnable, no CPU).
# THMUTEX is the mutex case: a high-priority thread blocked on a mutex
# while a lower-priority thread runs.  THSEM/THRECEIVE/THCONDVAR are NOT
# counted: a thread parked on a semaphore or message receive is waiting
# for work, not delayed by priority.
WAITING = (READY, "THMUTEX")


class Event:
    __slots__ = ("t", "cpu", "cls", "name", "pid", "tid", "priority", "policy")

    def __init__(self, t, cpu, cls, name, pid, tid, priority, policy):
        self.t = t
        self.cpu = cpu
        self.cls = cls
        self.name = name
        self.pid = pid
        self.tid = tid
        self.priority = priority
        self.policy = policy


def parse_trace(text):
    """Parse traceprinter text.  Returns (header, events, names)."""
    header = {}
    events = []
    names = {}
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        m = EVENT_RE.match(line)
        if m:
            t = int(m.group(1), 16)
            cpu = int(m.group(2))
            cls = m.group(3)
            name = m.group(4)
            rest = m.group(5) or ""
            pid = _int_or_none(PID_RE.search(rest))
            tid = _int_or_none(TID_RE.search(rest))
            priority = _int_or_none(PRIO_RE.search(rest))
            policy = _int_or_none(POLICY_RE.search(rest))
            events.append(Event(t, cpu, cls, name, pid, tid, priority, policy))
            i += 1
            continue
        hm = HEADER_RE.match(line)
        if hm and not line.startswith("t:"):
            header[hm.group(1)] = hm.group(2)
            i += 1
            continue
        # Multi-line name event: "    pid:<n>" then "    name:<text>" within 2 lines.
        # Last name wins: right after fork a child still carries the parent's
        # image name (e.g. bin/sh); after exec it becomes the real program
        # (e.g. tmp/rtload).  Keeping the first name mislabels the process.
        nm = NAME_PID_RE.match(line)
        if nm:
            pid = int(nm.group(1))
            for j in (i + 1, i + 2):
                if j < len(lines):
                    n2 = NAME_RE.match(lines[j])
                    if n2:
                        names[pid] = n2.group(1)
                        break
            i += 1
            continue
        i += 1
    return header, events, names


def _int_or_none(m):
    return int(m.group(1)) if m else None


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------

class ThreadStats:
    def __init__(self, pid, tid):
        self.pid = pid
        self.tid = tid
        self.priority = None
        self.policy = None
        self.run_s = 0.0
        self.ready_s = 0.0
        self.blocked_s = 0.0
        self.blocked_by_state = defaultdict(float)
        self.events = 0
        self.intervals = []  # (t_start_s, t_end_s, state, cpu)


def analyze(header, events, names, min_overlap_s=0.0001):
    """Build per-thread timelines and summaries.

    Returns a dict with everything the report generators need.
    """
    cps = None
    if "TRACE_CYCLES_PER_SEC" in header:
        try:
            cps = int(header["TRACE_CYCLES_PER_SEC"])
        except ValueError:
            cps = None

    thread_events = defaultdict(list)
    for ev in events:
        if ev.cls == "THREAD" and ev.pid is not None and ev.tid is not None:
            thread_events[(ev.pid, ev.tid)].append(ev)

    if not events:
        return {"cycles_per_sec": cps, "threads": [], "processes": [],
                "span_s": 0.0, "inversions": [], "event_count": 0,
                "wide": False, "header": header, "names": names}

    t0 = min(ev.t for ev in events)
    t1 = max(ev.t for ev in events)
    span_s = (t1 - t0) / cps if cps else 0.0

    threads = []
    wide = False
    for (pid, tid), evs in sorted(thread_events.items()):
        evs.sort(key=lambda e: e.t)
        st = ThreadStats(pid, tid)
        st.events = len(evs)
        for ev in evs:
            if ev.priority is not None:
                wide = True
                st.priority = ev.priority
            if ev.policy is not None:
                st.policy = ev.policy
        for k in range(len(evs)):
            start = evs[k].t
            end = evs[k + 1].t if k + 1 < len(evs) else t1
            if end <= start:
                continue
            dur_s = (end - start) / cps if cps else 0.0
            state = evs[k].name
            st.intervals.append(((start - t0) / cps if cps else 0.0,
                                 (end - t0) / cps if cps else 0.0,
                                 state, evs[k].cpu))
            if state == RUNNING:
                st.run_s += dur_s
            elif state == READY:
                st.ready_s += dur_s
            else:
                st.blocked_s += dur_s
                st.blocked_by_state[state] += dur_s
        threads.append(st)

    # Per-process roll-up.
    proc = defaultdict(lambda: {"run_s": 0.0, "ready_s": 0.0,
                                "blocked_s": 0.0, "threads": 0})
    for st in threads:
        p = proc[st.pid]
        p["run_s"] += st.run_s
        p["ready_s"] += st.ready_s
        p["blocked_s"] += st.blocked_s
        p["threads"] += 1
    processes = [{"pid": pid, "name": names.get(pid, "pid %d" % pid),
                  "run_s": v["run_s"], "ready_s": v["ready_s"],
                  "blocked_s": v["blocked_s"], "threads": v["threads"],
                  "cpu_pct": (v["run_s"] / span_s * 100.0) if span_s else 0.0}
                 for pid, v in sorted(proc.items(),
                                      key=lambda kv: -kv[1]["run_s"])]

    for st in threads:
        st.cpu_pct = (st.run_s / span_s * 100.0) if span_s else 0.0
        st.name = names.get(st.pid, "pid %d" % st.pid)
    threads.sort(key=lambda s: -s.run_s)

    inversions = find_inversions(threads, cps, min_overlap_s)
    return {"cycles_per_sec": cps, "threads": threads,
            "processes": processes, "span_s": span_s,
            "inversions": inversions, "event_count": len(events),
            "wide": wide, "header": header, "names": names}


def find_inversions(threads, cps, min_overlap_s=0.0001):
    """Flag likely priority inversions.

    A thread is WAITING (THREADY, or THMUTEX blocked on a mutex) while a
    strictly lower-priority thread is RUNNING on the same CPU.  Overlaps
    shorter than ``min_overlap_s`` (default 100 us) are preemption latency,
    not real inversions, and are ignored.  Returns a list of findings with
    the worst overlap per (ready thread, running thread) pair.  Each finding
    records which wait state the delayed thread was in (``wait_state``).
    """
    # Build per-CPU running intervals: (start_s, end_s, priority, pid, tid).
    running_by_cpu = defaultdict(list)
    for st in threads:
        if st.priority is None:
            continue
        for (s, e, state, cpu) in st.intervals:
            if state == RUNNING:
                running_by_cpu[cpu].append((s, e, st.priority, st.pid, st.tid))
    for cpu in running_by_cpu:
        running_by_cpu[cpu].sort()

    worst = {}
    for st in threads:
        if st.priority is None:
            continue
        for (s, e, state, cpu) in st.intervals:
            if state not in WAITING:
                continue
            for (rs, re_, rprio, rpid, rtid) in running_by_cpu.get(cpu, []):
                if rprio >= st.priority:
                    continue
                # Mutex waits only: a priority-0 (idle) thread running
                # while someone waits on a mutex is not an inversion --
                # the CPU is simply idle (the lock holder is not runnable
                # on this CPU).  A READY thread, by contrast, should
                # always preempt the idle thread, so it still counts.
                if state == "THMUTEX" and rprio == 0:
                    continue
                if re_ <= s or rs >= e:
                    continue
                overlap = min(e, re_) - max(s, rs)
                if overlap <= min_overlap_s:
                    continue
                key = (st.pid, st.tid, rpid, rtid)
                if key not in worst or overlap > worst[key]["overlap_s"]:
                    worst[key] = {"ready_pid": st.pid, "ready_tid": st.tid,
                                  "ready_priority": st.priority,
                                  "run_pid": rpid, "run_tid": rtid,
                                  "run_priority": rprio, "cpu": cpu,
                                  "overlap_s": overlap,
                                  "wait_state": state}
    return sorted(worst.values(), key=lambda f: -f["overlap_s"])


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------

def to_json(result):
    threads = [{
        "pid": st.pid, "tid": st.tid, "name": st.name,
        "priority": st.priority,
        "policy": POLICIES.get(st.policy, str(st.policy)) if st.policy else None,
        "run_s": round(st.run_s, 6), "ready_s": round(st.ready_s, 6),
        "blocked_s": round(st.blocked_s, 6),
        "cpu_pct": round(st.cpu_pct, 2), "events": st.events,
    } for st in result["threads"]]
    return {
        "cycles_per_sec": result["cycles_per_sec"],
        "span_s": round(result["span_s"], 6),
        "event_count": result["event_count"],
        "wide_mode": result["wide"],
        "threads": threads,
        "processes": result["processes"],
        "priority_inversions": [
            {**f, "overlap_s": round(f["overlap_s"], 6)}
            for f in result["inversions"]],
    }


def _state_color(state):
    if state == RUNNING:
        return "#2ca02c"
    if state == READY:
        return "#ff7f0e"
    return "#9e9e9e"


def to_html(result, title="QNX Trace Workbench"):
    span = result["span_s"]
    threads = result["threads"][:14]  # top 14 threads by CPU time
    width = 980
    lane_h = 22
    label_w = 210
    plot_w = width - label_w - 20
    top = 40
    height = top + len(threads) * lane_h + 60

    def x(t_s):
        return label_w + (t_s / span * plot_w if span else 0)

    parts = []
    parts.append("<!DOCTYPE html><html><head><meta charset='utf-8'>")
    parts.append("<title>%s</title>" % html.escape(title))
    parts.append("<style>body{font-family:system-ui,sans-serif;margin:24px;color:#222}"
                 "table{border-collapse:collapse;margin:12px 0}"
                 "td,th{border:1px solid #ccc;padding:4px 10px;text-align:right}"
                 "td:first-child,th:first-child{text-align:left}"
                 "h1{font-size:20px}h2{font-size:16px;margin-top:28px}"
                 ".warn{color:#b26a00}</style></head><body>")
    parts.append("<h1>%s</h1>" % html.escape(title))
    parts.append("<p>Trace span: %.3f s &middot; events: %d &middot; "
                 "cycles/sec: %s &middot; wide mode (priority/policy): %s</p>"
                 % (span, result["event_count"],
                    result["cycles_per_sec"] or "unknown",
                    "yes" if result["wide"] else "no"))
    if not result["wide"]:
        parts.append("<p class='warn'>Warning: no priority/policy fields found. "
                     "Capture with <code>tracelogger -w</code> for priority "
                     "analysis.</p>")

    # Timeline SVG.
    parts.append("<h2>Thread timeline (top %d by CPU time)</h2>" % len(threads))
    parts.append("<svg width='%d' height='%d' xmlns='http://www.w3.org/2000/svg'>"
                 % (width, height))
    # Time axis ticks.
    for frac in (0, 0.25, 0.5, 0.75, 1.0):
        tx = label_w + frac * plot_w
        parts.append("<line x1='%.1f' y1='%d' x2='%.1f' y2='%d' stroke='#ddd'/>"
                     % (tx, top - 6, tx, top + len(threads) * lane_h))
        parts.append("<text x='%.1f' y='%d' font-size='11' fill='#666'>%.0f ms</text>"
                     % (tx, top - 10, frac * span * 1000))
    for idx, st in enumerate(threads):
        y = top + idx * lane_h
        label = "%s tid %d (prio %s)" % (
            html.escape(st.name), st.tid,
            st.priority if st.priority is not None else "?")
        parts.append("<text x='4' y='%d' font-size='11'>%s</text>"
                     % (y + 15, label))
        for (s, e, state, _cpu) in st.intervals:
            if e <= s:
                continue
            parts.append(
                "<rect x='%.1f' y='%d' width='%.1f' height='14' fill='%s'>"
                "<title>%s %.2f-%.2f ms</title></rect>"
                % (x(s), y + 3, max(0.5, x(e) - x(s)), _state_color(state),
                   state, s * 1000, e * 1000))
    parts.append("</svg>")
    parts.append("<p><span style='color:#2ca02c'>&#9632;</span> running &nbsp; "
                 "<span style='color:#ff7f0e'>&#9632;</span> ready (waiting for CPU) "
                 "&nbsp; <span style='color:#9e9e9e'>&#9632;</span> blocked</p>")

    # Per-thread table.
    parts.append("<h2>CPU time per thread</h2><table>"
                 "<tr><th>Process</th><th>tid</th><th>Priority</th><th>Policy</th>"
                 "<th>Running (s)</th><th>Ready (s)</th><th>Blocked (s)</th>"
                 "<th>CPU %</th></tr>")
    for st in result["threads"]:
        parts.append("<tr><td>%s (pid %d)</td><td>%d</td><td>%s</td><td>%s</td>"
                     "<td>%.3f</td><td>%.3f</td><td>%.3f</td><td>%.1f</td></tr>"
                     % (html.escape(st.name), st.pid, st.tid,
                        st.priority if st.priority is not None else "-",
                        POLICIES.get(st.policy, st.policy or "-"),
                        st.run_s, st.ready_s, st.blocked_s, st.cpu_pct))
    parts.append("</table>")

    # Per-process table.
    parts.append("<h2>CPU time per process</h2><table>"
                 "<tr><th>Process</th><th>pid</th><th>Threads</th>"
                 "<th>Running (s)</th><th>CPU %</th></tr>")
    for p in result["processes"]:
        parts.append("<tr><td>%s</td><td>%d</td><td>%d</td><td>%.3f</td>"
                     "<td>%.1f</td></tr>"
                     % (html.escape(p["name"]), p["pid"], p["threads"],
                        p["run_s"], p["cpu_pct"]))
    parts.append("</table>")

    # Priority inversions.
    parts.append("<h2>Possible priority inversions</h2>")
    if not result["wide"]:
        parts.append("<p>Not evaluated: wide mode data missing.</p>")
    elif not result["inversions"]:
        parts.append("<p>None found: no lower-priority thread ran while a "
                     "higher-priority thread waited for a CPU.</p>")
    else:
        parts.append("<table><tr><th>Waiting thread</th><th>Its priority</th>"
                     "<th>Running thread</th><th>Its priority</th><th>CPU</th>"
                     "<th>Overlap (ms)</th></tr>")
        for f in result["inversions"][:20]:
            parts.append("<tr><td>pid %d tid %d</td><td>%d</td>"
                         "<td>pid %d tid %d</td><td>%d</td><td>%d</td>"
                         "<td>%.2f</td></tr>"
                         % (f["ready_pid"], f["ready_tid"], f["ready_priority"],
                            f["run_pid"], f["run_tid"], f["run_priority"],
                            f["cpu"], f["overlap_s"] * 1000))
        parts.append("</table>")
    parts.append("</body></html>")
    return "".join(parts)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("trace", help="traceprinter text output file")
    ap.add_argument("--html", required=True, help="HTML report to write")
    ap.add_argument("--json", help="JSON summary to write")
    ap.add_argument("--min-overlap-ms", type=float, default=0.1,
                    help="ignore priority-inversion overlaps shorter than "
                         "this many ms (preemption latency, default 0.1)")
    args = ap.parse_args(argv)

    with open(args.trace, "r", errors="replace") as f:
        text = f.read()
    header, events, names = parse_trace(text)
    result = analyze(header, events, names,
                     min_overlap_s=args.min_overlap_ms / 1000.0)

    with open(args.html, "w") as f:
        f.write(to_html(result))
    if args.json:
        with open(args.json, "w") as f:
            json.dump(to_json(result), f, indent=1)

    print("events: %d  span: %.3f s  threads: %d  processes: %d  "
          "inversions: %d" % (result["event_count"], result["span_s"],
                              len(result["threads"]),
                              len(result["processes"]),
                              len(result["inversions"])))
    print("wrote %s" % args.html)
    return 0


if __name__ == "__main__":
    sys.exit(main())
