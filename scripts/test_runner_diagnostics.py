import json
import io
import signal
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from runner_diagnostics import main, snapshot


class RunnerDiagnosticsTests(unittest.TestCase):
    def test_snapshot_reports_processes_and_memory_without_command_lines(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "stat").write_text("cpu 100 0 100 800 0 0 0 0 0 0\n")
            (root / "meminfo").write_text("MemTotal:       100 kB\nMemAvailable:    40 kB\n")
            process = root / "123"
            process.mkdir()
            (process / "stat").write_text("123 (python worker) S 0 0 0 0 0 0 0 0 0 0 10 5 0 0 0 0 0 0 0 0 0 3\n")
            (process / "comm").write_text("python\n")
            with patch("runner_diagnostics.os.getloadavg", return_value=(1.0, 0.5, 0.25)), patch(
                "runner_diagnostics.os.sysconf", return_value=4096
            ):
                result, _ = snapshot(root)
            self.assertEqual(result["process_count"], 1)
            self.assertEqual(result["memory_bytes"], {"MemTotal": 102400, "MemAvailable": 40960})
            self.assertEqual(result["top_rss"][0]["name"], "python")
            self.assertNotIn("cmdline", json.dumps(result))

    def test_main_flushes_start_marker_and_samples_to_stdout_and_artifact(self):
        class FakeEvent:
            def __init__(self):
                self.waits = iter((False, True))

            def set(self):
                return None

            def wait(self, _interval):
                return next(self.waits)

        samples = iter(
            (
                ({"timestamp": "2026-01-01T00:00:00Z"}, (1, {})),
                ({"timestamp": "2026-01-01T00:00:01Z"}, (2, {})),
                ({"timestamp": "2026-01-01T00:00:02Z"}, (3, {})),
            )
        )
        class TrackingStdout(io.StringIO):
            def __init__(self):
                super().__init__()
                self.flushes = 0

            def flush(self):
                self.flushes += 1
                super().flush()

        stdout = TrackingStdout()
        with tempfile.TemporaryDirectory() as directory, patch.object(
            sys, "argv", ["runner_diagnostics.py", "--interval", "0", "--output", str(Path(directory) / "diagnostics.jsonl")]
        ), patch("runner_diagnostics.threading.Event", FakeEvent), patch("runner_diagnostics.signal.signal"), patch(
            "runner_diagnostics.snapshot", side_effect=lambda **_kwargs: next(samples)
        ), patch("sys.stdout", stdout):
            main()

            lines = stdout.getvalue().splitlines()
            artifact = (Path(directory) / "diagnostics.jsonl").read_text().splitlines()
        self.assertRegex(lines[0], r"^runner diagnostics started at \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        self.assertEqual([json.loads(line) for line in lines[1:]], [json.loads(line) for line in artifact])
        self.assertEqual(len(artifact), 3)
        self.assertEqual(stdout.flushes, 4)

    def test_sigterm_requests_final_snapshot(self):
        class FakeEvent:
            def __init__(self):
                self.stopped = False

            def set(self):
                self.stopped = True

            def wait(self, _interval):
                signal_handlers[signal.SIGTERM](signal.SIGTERM, None)
                return self.stopped

        signal_handlers = {}
        samples = iter(((self._sample("00"), (1, {})), (self._sample("01"), (2, {}))))
        with tempfile.TemporaryDirectory() as directory, patch.object(
            sys, "argv", ["runner_diagnostics.py", "--interval", "0", "--output", str(Path(directory) / "diagnostics.jsonl")]
        ), patch("runner_diagnostics.threading.Event", FakeEvent), patch(
            "runner_diagnostics.signal.signal", side_effect=lambda number, handler: signal_handlers.__setitem__(number, handler)
        ), patch("runner_diagnostics.snapshot", side_effect=lambda **_kwargs: next(samples)), patch(
            "sys.stdout", new_callable=io.StringIO
        ):
            main()
            artifact = (Path(directory) / "diagnostics.jsonl").read_text().splitlines()
        self.assertEqual(len(artifact), 2)

    @staticmethod
    def _sample(seconds):
        return {"timestamp": f"2026-01-01T00:00:{seconds}Z"}


class RunnerDiagnosticsWorkflowTests(unittest.TestCase):
    def test_workflow_tees_background_diagnostics_and_stops_process_group(self):
        workflow = Path(__file__).parent.parent / ".github/workflows/opencode.yml"
        contents = workflow.read_text()
        start = contents.split("- name: Start runner diagnostics", 1)[1].split("- name: Configure repository git identity", 1)[0]
        stop = contents.split("- name: Stop runner diagnostics", 1)[1].split("- name: Upload runner diagnostics", 1)[0]
        self.assertIn("mkfifo", start)
        self.assertIn("setsid bash -c", start)
        self.assertIn("printf '%s\\n' \"$tee_pid\"", start)
        self.assertIn('printf "%s\\\\n" "$python_pid"', start)
        self.assertIn('runner-diagnostics.python.pid', start)
        self.assertIn('tee -a "$RUNNER_TEMP/runner-diagnostics.stdout"', start)
        self.assertIn('"$RUNNER_TEMP/runner-diagnostics.jsonl"', start)
        self.assertIn('"$RUNNER_TEMP/runner-diagnostics.stdout"', start)
        self.assertIn('diagnostics_fifo', start)
        self.assertIn('[[ -s "$RUNNER_TEMP/runner-diagnostics.python.pid" ]]', start)
        self.assertIn('kill -TERM -- "-$pid"', stop)
        self.assertIn('kill -KILL -- "-$pid"', stop)
        self.assertIn('runner-diagnostics.tee.pid', stop)
        self.assertIn('wait "$tee_pid"', stop)
        self.assertIn('if kill -0 "$tee_pid" 2>/dev/null; then', stop)
        self.assertIn('Runner diagnostics tee $tee_pid did not exit.', stop)
        self.assertLess(stop.index('kill -TERM "$python_pid"'), stop.index('kill -TERM -- "-$pid"'))


if __name__ == "__main__":
    unittest.main()
