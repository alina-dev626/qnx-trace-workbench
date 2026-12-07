#!/usr/bin/env python3
"""Tests for traceworkbench.py.  Run:  python3 -m unittest discover -s tests -v"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import traceworkbench as tw

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures")


def load(name):
    with open(os.path.join(FIX, name)) as f:
        return f.read()


class TestTutorialLines(unittest.TestCase):
    """The verbatim lines from the QNX tutorial must parse exactly."""

    def setUp(self):
        self.header, self.events, self.names = tw.parse_trace(
            load("tutorial_lines.txt"))
        self.result = tw.analyze(self.header, self.events, self.names)

    def test_header(self):
        self.assertEqual(self.header["TRACE_CYCLES_PER_SEC"], "2648529944")
        self.assertIn("-w", self.header["TRACE_TRACELOGGER_ARGS"])

    def test_events_parsed(self):
        self.assertEqual(len(self.events), 4)
        e = self.events[0]
        self.assertEqual((e.pid, e.tid), (725013, 4))
        self.assertEqual(e.name, "THSEM")
        self.assertEqual(e.priority, 10)
        self.assertEqual(e.policy, 2)

    def test_name_resolution(self):
        self.assertEqual(self.names.get(725013), "system/bin/tracelogger")

    def test_durations_match_tutorial(self):
        # Tutorial: blocked ~1.73 ms, then ready ~1.52 ms.
        st = self.result["threads"][0]
        self.assertAlmostEqual(st.blocked_s * 1000, 1.73, delta=0.02)
        self.assertAlmostEqual(st.ready_s * 1000, 1.52, delta=0.02)
        self.assertGreater(st.run_s, 0.003)

    def test_wide_mode(self):
        self.assertTrue(self.result["wide"])


class TestSyntheticTrace(unittest.TestCase):
    def setUp(self):
        self.header, self.events, self.names = tw.parse_trace(load("synth.txt"))
        self.result = tw.analyze(self.header, self.events, self.names)
        with open(os.path.join(FIX, "expected.json")) as f:
            self.expected = json.load(f)

    def test_span(self):
        self.assertAlmostEqual(self.result["span_s"],
                               self.expected["span_s"], delta=0.001)

    def test_per_thread_times(self):
        got = {(st.pid, st.tid): st for st in self.result["threads"]}
        for key, exp in self.expected["threads"].items():
            pid, tid = map(int, key.split("/"))
            st = got[(pid, tid)]
            self.assertAlmostEqual(st.run_s, exp["run_s"], delta=0.001)
            self.assertAlmostEqual(st.ready_s, exp["ready_s"], delta=0.001)
            self.assertAlmostEqual(st.blocked_s, exp["blocked_s"], delta=0.001)

    def test_inversion_found(self):
        inv = self.result["inversions"]
        self.assertEqual(len(inv), 1)
        f = inv[0]
        exp = self.expected["inversions"][0]
        for k in ("ready_pid", "ready_tid", "ready_priority",
                  "run_pid", "run_tid", "run_priority", "cpu"):
            self.assertEqual(f[k], exp[k])
        self.assertAlmostEqual(f["overlap_s"], exp["overlap_s"], delta=0.001)

    def test_processes_roll_up(self):
        procs = {p["pid"]: p for p in self.result["processes"]}
        self.assertAlmostEqual(procs[100]["run_s"], 0.071 + 0.038, delta=0.001)
        self.assertEqual(procs[100]["name"], "rtload")
        self.assertEqual(procs[1]["name"], "procnto")

    def test_html_report(self):
        html_doc = tw.to_html(self.result)
        self.assertIn("<svg", html_doc)
        self.assertIn("rtload", html_doc)
        self.assertIn("Possible priority inversions", html_doc)
        self.assertIn("pid 100 tid 1", html_doc)

    def test_json_report(self):
        data = tw.to_json(self.result)
        self.assertEqual(data["event_count"], len(self.events))
        self.assertEqual(len(data["priority_inversions"]), 1)
        self.assertTrue(data["wide_mode"])


class TestNonWideMode(unittest.TestCase):
    def test_missing_priority_disables_inversion_check(self):
        text = ("  TRACE_CYCLES_PER_SEC:: 1000000\n"
                "t:0x0 CPU:00 THREAD          :THRUNNING          pid:1 tid:1\n"
                "t:0x100000 CPU:00 THREAD          :THREADY            pid:1 tid:1\n"
                "t:0x200000 CPU:00 THREAD          :THRUNNING          pid:1 tid:1\n")
        header, events, names = tw.parse_trace(text)
        result = tw.analyze(header, events, names)
        self.assertFalse(result["wide"])
        self.assertEqual(result["inversions"], [])
        self.assertIn("tracelogger -w", tw.to_html(result))

    def test_empty_trace(self):
        header, events, names = tw.parse_trace("")
        result = tw.analyze(header, events, names)
        self.assertEqual(result["threads"], [])
        self.assertEqual(result["span_s"], 0.0)

    def test_sub_threshold_overlap_is_not_an_inversion(self):
        # A 50 us overlap is preemption latency, not an inversion.
        # cycles/sec = 1e6, so 50 us = 50 cycles.
        text = ("  TRACE_CYCLES_PER_SEC:: 1000000\n"
                "t:0x0 CPU:00 THREAD          :THRUNNING          pid:1 tid:1 priority:10 policy:2\n"
                "t:0x64 CPU:00 THREAD          :THREADY            pid:2 tid:1 priority:20 policy:1\n"
                "t:0x96 CPU:00 THREAD          :THRUNNING          pid:2 tid:1 priority:20 policy:1\n"
                "t:0xc8 CPU:00 THREAD          :THRECEIVE          pid:1 tid:1 priority:10 policy:2\n"
                "t:0xc8 CPU:00 THREAD          :THRECEIVE          pid:2 tid:1 priority:20 policy:1\n")
        header, events, names = tw.parse_trace(text)
        result = tw.analyze(header, events, names)
        self.assertEqual(result["inversions"], [])
        # ...but with a zero threshold the same trace is flagged.
        header, events, names = tw.parse_trace(text)
        result = tw.analyze(header, events, names, min_overlap_s=0.0)
        self.assertEqual(len(result["inversions"]), 1)

    def test_mutex_wait_is_an_inversion(self):
        # A high-priority thread blocked on a mutex (THMUTEX) for 5 ms
        # while a lower-priority thread runs is a priority inversion,
        # and the finding records the wait state.
        text = ("  TRACE_CYCLES_PER_SEC:: 1000000\n"
                "t:0x0 CPU:00 THREAD          :THRUNNING          pid:1 tid:1 priority:10 policy:2\n"
                "t:0x0 CPU:00 THREAD          :THMUTEX            pid:2 tid:1 priority:20 policy:1\n"
                "t:0x1388 CPU:00 THREAD          :THRUNNING          pid:2 tid:1 priority:20 policy:1\n"
                "t:0x1388 CPU:00 THREAD          :THRECEIVE          pid:1 tid:1 priority:10 policy:2\n"
                "t:0x1388 CPU:00 THREAD          :THRECEIVE          pid:2 tid:1 priority:20 policy:1\n")
        header, events, names = tw.parse_trace(text)
        result = tw.analyze(header, events, names)
        self.assertEqual(len(result["inversions"]), 1)
        f = result["inversions"][0]
        self.assertEqual(f["wait_state"], "THMUTEX")
        self.assertEqual(f["ready_pid"], 2)
        self.assertEqual(f["run_pid"], 1)
        self.assertAlmostEqual(f["overlap_s"], 0.005, delta=0.001)

    def test_semaphore_wait_is_not_an_inversion(self):
        # Same shape, but the high-priority thread is parked on a
        # semaphore (THSEM) waiting for work: not a priority inversion.
        text = ("  TRACE_CYCLES_PER_SEC:: 1000000\n"
                "t:0x0 CPU:00 THREAD          :THRUNNING          pid:1 tid:1 priority:10 policy:2\n"
                "t:0x0 CPU:00 THREAD          :THSEM              pid:2 tid:1 priority:20 policy:1\n"
                "t:0x1388 CPU:00 THREAD          :THRUNNING          pid:2 tid:1 priority:20 policy:1\n"
                "t:0x1388 CPU:00 THREAD          :THRECEIVE          pid:1 tid:1 priority:10 policy:2\n"
                "t:0x1388 CPU:00 THREAD          :THRECEIVE          pid:2 tid:1 priority:20 policy:1\n")
        header, events, names = tw.parse_trace(text)
        result = tw.analyze(header, events, names)
        self.assertEqual(result["inversions"], [])

    def test_mutex_wait_vs_idle_is_not_an_inversion(self):
        # A mutex waiter overlapped only by the priority-0 idle thread
        # is not an inversion: the CPU is simply idle, nobody is being
        # delayed.  But a READY thread overlapped by the idle thread is
        # still an inversion (it should have preempted it).
        text = ("  TRACE_CYCLES_PER_SEC:: 1000000\n"
                "t:0x0 CPU:00 THREAD          :THRUNNING          pid:1 tid:1 priority:0 policy:1\n"
                "t:0x0 CPU:00 THREAD          :THMUTEX            pid:2 tid:1 priority:20 policy:1\n"
                "t:0x1388 CPU:00 THREAD          :THRUNNING          pid:2 tid:1 priority:20 policy:1\n"
                "t:0x1388 CPU:00 THREAD          :THRECEIVE          pid:1 tid:1 priority:0 policy:1\n"
                "t:0x1388 CPU:00 THREAD          :THRECEIVE          pid:2 tid:1 priority:20 policy:1\n")
        header, events, names = tw.parse_trace(text)
        result = tw.analyze(header, events, names)
        self.assertEqual(result["inversions"], [])
        # Same shape with THREADY instead of THMUTEX: still flagged.
        text = text.replace("THMUTEX", "THREADY")
        header, events, names = tw.parse_trace(text)
        result = tw.analyze(header, events, names)
        self.assertEqual(len(result["inversions"]), 1)

    def test_name_last_wins_after_exec(self):
        # A child still carries the parent's image name right after fork
        # (bin/sh); after exec it is the real program (tmp/rtload).
        # The report must show the post-exec name.
        text = ("  TRACE_CYCLES_PER_SEC:: 1000000\n"
                "t:0x0 CPU:00 THREAD          :THRUNNING          pid:100 tid:1 priority:10 policy:2\n"
                "    pid:100\n"
                "    name:bin/sh\n"
                "t:0x100000 CPU:00 THREAD          :THREADY            pid:100 tid:1 priority:10 policy:2\n"
                "    pid:100\n"
                "    name:tmp/rtload\n")
        header, events, names = tw.parse_trace(text)
        self.assertEqual(names.get(100), "tmp/rtload")
        result = tw.analyze(header, events, names)
        self.assertEqual(result["threads"][0].name, "tmp/rtload")


class TestCli(unittest.TestCase):
    def test_cli_writes_html_and_json(self):
        with tempfile.TemporaryDirectory() as d:
            html_path = os.path.join(d, "r.html")
            json_path = os.path.join(d, "r.json")
            rc = tw.main([os.path.join(FIX, "synth.txt"),
                          "--html", html_path, "--json", json_path])
            self.assertEqual(rc, 0)
            self.assertTrue(os.path.getsize(html_path) > 1000)
            with open(json_path) as f:
                data = json.load(f)
            self.assertEqual(len(data["threads"]), 3)


if __name__ == "__main__":
    unittest.main()
