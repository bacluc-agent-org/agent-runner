import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path


ROOT = Path(__file__).parent.parent
SCRIPT = ROOT / "scripts/bootstrap_opencode_plugins.sh"


class BootstrapTests(unittest.TestCase):
    def run_bootstrap(self, root, source="source-a", timeout=None, warmup=None):
        env = os.environ.copy()
        env.update(
            HOME=str(root / "home"),
            GITHUB_WORKSPACE=str(root / "workspace"),
            XDG_CACHE_HOME=str(root / "cache"),
            PATH=f"{root / 'bin'}:{env['PATH']}",
        )
        if timeout is not None:
            env["OPENCODE_BOOTSTRAP_LOCK_TIMEOUT_SECONDS"] = str(timeout)
        command = [str(SCRIPT), source, str(warmup or root / "warmup.sh")]
        return subprocess.run(command, env=env, text=True, capture_output=True)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "bin").mkdir()
        (self.root / "workspace/.opencode").mkdir(parents=True)
        (self.root / "home").mkdir()
        (self.root / "cache").mkdir()
        (self.root / "workspace/.opencode/package-lock.json").write_text('{"lockfileVersion": 3}\n')
        (self.root / "bin/opencode").write_text("#!/bin/sh\nprintf '2.2.5\\n'\n")
        (self.root / "bin/opencode").chmod(0o755)
        (self.root / "warmup.sh").write_text(
            "#!/bin/sh\n"
            "count=$(cat \"$XDG_CACHE_HOME/count\" 2>/dev/null || echo 0)\n"
            "count=$((count + 1))\nprintf '%s\\n' \"$count\" > \"$XDG_CACHE_HOME/count\"\n"
            "printf '%s\\n' \"$count\" > \"$XDG_CACHE_HOME/active\"\n"
            "sleep 0.2\n"
            "rm -f \"$XDG_CACHE_HOME/active\"\n"
        )
        (self.root / "warmup.sh").chmod(0o755)

    def tearDown(self):
        self.temp.cleanup()

    def test_serializes_install_and_skips_marker(self):
        processes = [subprocess.Popen([str(SCRIPT), "source-a", str(self.root / "warmup.sh")], env={**os.environ, "HOME": str(self.root / "home"), "GITHUB_WORKSPACE": str(self.root / "workspace"), "XDG_CACHE_HOME": str(self.root / "cache"), "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}"}) for _ in range(5)]
        self.assertTrue(all(process.wait() == 0 for process in processes))
        self.assertEqual((self.root / "cache/count").read_text().strip(), "1")
        self.assertEqual(self.run_bootstrap(self.root).returncode, 0)
        self.assertEqual((self.root / "cache/count").read_text().strip(), "1")

    def test_identity_change_runs_again(self):
        self.assertEqual(self.run_bootstrap(self.root).returncode, 0)
        self.assertEqual(self.run_bootstrap(self.root, source="source-b").returncode, 0)
        self.assertEqual((self.root / "cache/count").read_text().strip(), "2")

    def test_package_lock_change_runs_again_and_preserves_existing_marker(self):
        self.assertEqual(self.run_bootstrap(self.root).returncode, 0)
        marker_dir = self.root / "cache/opencode/npm/.bootstrap-complete"
        original_markers = set(marker_dir.iterdir())
        (self.root / "workspace/.opencode/package-lock.json").write_text(
            '{"lockfileVersion": 3, "packages": {}}\n'
        )
        self.assertEqual(self.run_bootstrap(self.root).returncode, 0)
        self.assertEqual((self.root / "cache/count").read_text().strip(), "2")
        self.assertTrue(original_markers.issubset(set(marker_dir.iterdir())))

    def test_cli_version_change_runs_again(self):
        self.assertEqual(self.run_bootstrap(self.root).returncode, 0)
        (self.root / "bin/opencode").write_text("#!/bin/sh\nprintf '2.2.6\\n'\n")
        (self.root / "bin/opencode").chmod(0o755)
        self.assertEqual(self.run_bootstrap(self.root).returncode, 0)
        self.assertEqual((self.root / "cache/count").read_text().strip(), "2")

    def test_failed_bootstrap_does_not_create_marker(self):
        failed = self.run_bootstrap(self.root, warmup=self.root / "missing.sh")
        self.assertNotEqual(failed.returncode, 0)
        marker_dir = self.root / "cache/opencode/npm/.bootstrap-complete"
        self.assertEqual(list(marker_dir.glob("*")), [])

    def test_lock_timeout(self):
        lock = self.root / "cache/opencode/plugin-bootstrap.lock"
        lock.parent.mkdir(parents=True)
        holder = subprocess.Popen(["flock", str(lock), "sleep", "1"])
        time.sleep(0.1)
        try:
            timed_out = self.run_bootstrap(self.root, timeout=0.05)
        finally:
            holder.wait()
        self.assertEqual(timed_out.returncode, 75)

    def test_preserves_warmup_status(self):
        failing = self.root / "failing.sh"
        failing.write_text("#!/bin/sh\nexit 23\n")
        failing.chmod(0o755)
        result = self.run_bootstrap(self.root, warmup=failing)
        self.assertEqual(result.returncode, 23)
