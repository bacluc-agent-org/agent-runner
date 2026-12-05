import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from runner_diagnostics import snapshot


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


if __name__ == "__main__":
    unittest.main()
