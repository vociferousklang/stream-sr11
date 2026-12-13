"""The observer must be optional, bounded and independent of playback."""
import subprocess
import threading
import unittest
from unittest.mock import patch

from streamsr11 import dlna_shadow as shadow
from tools.macos_backend import build_parser


def sample(observer):
    observer.observe("PLAYING", "0:00:01", "0:03:00", 0, 1000, 180000, True)


class ShadowTests(unittest.TestCase):
    def test_disabled_by_default(self):
        self.assertFalse(build_parser().parse_args([]).dlna_shadow)

    def test_filter_and_input_contract(self):
        reply = subprocess.CompletedProcess([], 0, b"Playing\t1000\t180000\t1\n")
        with patch.object(shadow.subprocess, "run", return_value=reply) as run:
            observer = shadow.DlnaShadow()
            sample(observer)
            for value in ("private-title", "0:01:00\nPLAYING", "0" * 1000, "127.0.0.1"):
                observer.observe("PLAYING", value, "", None, 0, None, False)
            observer.observe("unknown", "", "", None, 0, None, False)
            result = observer.close()
        self.assertEqual(result["skipped"], 5)
        self.assertEqual(result["compared"], 1)
        self.assertEqual(result["mismatches"], 0)
        self.assertEqual(run.call_args.kwargs["input"], b"PLAYING\t0:00:01\t0:03:00\t0\n")
        self.assertEqual(run.call_args.kwargs["env"], {})
        self.assertNotIn("private-title", str(result))

    def test_divergence_counts_samples_and_fields_separately(self):
        reply = subprocess.CompletedProcess([], 0, b"Paused\t1000\t-\t0\n")
        with patch.object(shadow.subprocess, "run", return_value=reply):
            observer = shadow.DlnaShadow()
            sample(observer)
            report = observer.close()
        self.assertEqual(report["mismatches"], 1)
        self.assertEqual([report[k] for k in ("state", "position", "duration", "movement")],
                         [1, 0, 1, 1])

    def test_decision_history_is_bounded_and_resets_on_outage(self):
        observer = shadow.DlnaShadow()
        lines = []

        def capture(batch):
            lines.extend(line for line, _ in batch)
            return [([], expected[-1]) for _, expected in batch]

        def poll(now, recovery=False):
            observer.observe("PLAYING", "0:00:01", "0:03:00", 0, 1000, 180000, True,
                             decision=(now, "same", True, recovery, 180000,
                                       "Recover" if recovery else "Hold"))

        with patch.object(shadow, "_compare", capture):
            poll(0)
            poll(1)
            poll(5)
            poll(6, True)
            report = observer.close()
        self.assertEqual(report["decisions"], 4)
        self.assertEqual(report["decision_mismatches"], 0)
        self.assertIn("1000/0:00:01/0:03:00", lines[1])
        self.assertNotIn("/", lines[2])
        self.assertTrue(lines[3].endswith("same,1,1,180000\n"))
        self.assertNotIn("Recover", "".join(lines))

    def test_old_helper_cannot_report_false_agreement(self):
        reply = subprocess.CompletedProcess([], 0, b"Playing\t1000\t180000\t1\n")
        with patch.object(shadow.subprocess, "run", return_value=reply):
            observer = shadow.DlnaShadow()
            observer.observe("PLAYING", "0:00:01", "0:03:00", 0, 1000, 180000, True,
                             decision=(1, "same", True, False, 180000, "Hold"))
            report = observer.close()
        self.assertEqual(report["decisions"], 0)
        self.assertEqual(report["failures"], 1)

    def test_failed_batches_disable_worker(self):
        for error in (FileNotFoundError(), subprocess.TimeoutExpired("helper", 1)):
            with self.subTest(error=error), patch.object(shadow.subprocess, "run", side_effect=error) as run:
                observer = shadow.DlnaShadow()
                sample(observer)
                result = observer.close()
                sample(observer)
                self.assertEqual(observer.close(), result)
                self.assertEqual(result["failures"], 1)
                self.assertEqual(result["dropped"], 1)
                self.assertTrue(result["complete"])
                self.assertEqual(run.call_count, 1)

    def test_malformed_response_rejects_entire_batch(self):
        for output in (b"", b"Playing\t0\t-\t0\nunknown\n", b"Play\n", b"\xff"):
            reply = subprocess.CompletedProcess([], 0, output)
            with patch.object(shadow.subprocess, "run", return_value=reply):
                observer = shadow.DlnaShadow()
                sample(observer)
                result = observer.close()
                self.assertEqual(result["failures"], 1)
                self.assertEqual(result["compared"], 0)

    def test_slow_worker_cannot_block_producer_or_grow_queue(self):
        entered, release = threading.Event(), threading.Event()

        def blocked(batch):
            entered.set()
            if not release.wait(3):
                raise TimeoutError
            return [([], None) for _ in batch]

        with patch.object(shadow, "_compare", blocked):
            observer = shadow.DlnaShadow()
            try:
                for _ in range(16):
                    sample(observer)
                self.assertTrue(entered.wait(2))
                for _ in range(1000):
                    sample(observer)
            finally:
                release.set()
                result = observer.close()
        self.assertEqual(result["compared"], 32)
        self.assertEqual(result["dropped"], 984)
        self.assertEqual(result["failures"], 0)
