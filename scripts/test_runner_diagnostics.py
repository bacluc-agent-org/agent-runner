import json
import io
import os
import signal
import subprocess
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
        samples = iter(((self._sample("00"), (1, {})), (self._sample("01"), (2, {})), (self._sample("02"), (3, {}))))
        with tempfile.TemporaryDirectory() as directory, patch.object(
            sys, "argv", ["runner_diagnostics.py", "--interval", "0", "--output", str(Path(directory) / "diagnostics.jsonl"), "--termination-metadata", str(Path(directory) / "metadata.json")]
        ), patch("runner_diagnostics.threading.Event", FakeEvent), patch(
            "runner_diagnostics.signal.signal", side_effect=lambda number, handler: signal_handlers.__setitem__(number, handler)
        ), patch("runner_diagnostics.snapshot", side_effect=lambda **_kwargs: next(samples)), patch(
            "sys.stdout", new_callable=io.StringIO
        ):
            (Path(directory) / "metadata.json").write_text('{"classification":"signal-143","original_run_url":"https://github.com/o/r/actions/runs/1"}')
            main()
            artifact = (Path(directory) / "diagnostics.jsonl").read_text().splitlines()
        records = [json.loads(line) for line in artifact]
        self.assertEqual(records[-2]["type"], "termination_metadata")
        self.assertEqual(records[-2]["classification"], "signal-143")
        self.assertEqual(records[-1]["final"], True)
        self.assertEqual(len(records), 3)

    def test_partial_jsonl_tail_is_separated_from_appended_records(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "diagnostics.jsonl"
            output.write_text('{"partial":')
            metadata = Path(directory) / "metadata.json"
            metadata.write_text('{"partial":')
            samples = iter(((self._sample("00"), (1, {})), (self._sample("01"), (2, {}))))
            class FinishedEvent:
                def set(self):
                    return None

                def wait(self, _interval):
                    return True

            with patch.object(sys, "argv", ["runner_diagnostics.py", "--interval", "0", "--output", str(output), "--termination-metadata", str(metadata)]), patch(
                "runner_diagnostics.threading.Event", FinishedEvent
            ), patch("runner_diagnostics.signal.signal"), patch("runner_diagnostics.snapshot", side_effect=lambda **_kwargs: next(samples)), patch("sys.stdout", new_callable=io.StringIO):
                main()
            appended = output.read_text().splitlines()[1:]
            self.assertTrue(all(isinstance(json.loads(line), dict) for line in appended))
            self.assertEqual(json.loads(appended[-2])["type"], "termination_metadata")

    def test_unavailable_proc_resources_do_not_crash_snapshot(self):
        with tempfile.TemporaryDirectory() as directory, patch("runner_diagnostics.os.getloadavg", side_effect=OSError), patch(
            "runner_diagnostics.os.sysconf", side_effect=ValueError
        ):
            result, _ = snapshot(directory)
        self.assertEqual(result["process_count"], 0)
        self.assertEqual(result["memory_bytes"], {})
        self.assertEqual(result["load"], [])

    def test_fifo_output_warns_and_returns_without_crashing(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "diagnostics.fifo"
            os.mkfifo(output)
            stderr = io.StringIO()
            with patch.object(sys, "argv", ["runner_diagnostics.py", "--output", str(output)]), patch(
                "sys.stderr", stderr
            ):
                main()
        self.assertIn("not a regular file", stderr.getvalue())

    @staticmethod
    def _sample(seconds):
        return {"timestamp": f"2026-01-01T00:00:{seconds}Z"}


class RunnerDiagnosticsWorkflowTests(unittest.TestCase):
    def test_workflow_keeps_diagnostics_stream_with_coordinator(self):
        workflow = Path(__file__).parent.parent / ".github/workflows/opencode.yml"
        contents = workflow.read_text()
        self.assertNotIn("- name: Start runner diagnostics", contents)
        start = contents.split("- name: Run coordinator", 1)[1].split("- name: Fatal guard", 1)[0]
        stop = contents.split("- name: Stop runner diagnostics", 1)[1].split("- name: Stage surviving run evidence", 1)[0]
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
        self.assertIn('read_pid()', stop)
        self.assertIn('rm -f "$RUNNER_TEMP/runner-diagnostics.fifo"', stop)
        coordinator = start.index('timeout "${COORDINATOR_TIMEOUT}m"')
        self.assertLess(start.index("tee -a"), coordinator)
        self.assertLess(start.index("setsid bash -c"), coordinator)

    def test_periodic_samples_reach_live_stream_before_coordinator_step_ends(self):
        script = """
        set -Eeuo pipefail
        fifo="$RUNNER_TEMP/diagnostics.fifo"
        mkfifo "$fifo"
        tee "$RUNNER_TEMP/live.log" < "$fifo" &
        tee_pid=$!
        setsid bash -c 'python3 "$1" --interval 0.05 --output "$2" < /dev/null 2>&1 &
          python_pid=$!
          printf "%s\\n" "$python_pid" > "$3"
          wait "$python_pid"' _ "$DIAGNOSTICS" "$RUNNER_TEMP/artifact.jsonl" "$RUNNER_TEMP/python.pid" > "$fifo" 2>&1 &
        group_pid=$!
        for _ in {1..50}; do
          [[ -s "$RUNNER_TEMP/python.pid" ]] && break
          sleep 0.01
        done
        printf 'coordinator started\\n'
        artifact_lines=()
        for _ in {1..100}; do
          if [[ -s "$RUNNER_TEMP/artifact.jsonl" ]]; then readarray -t artifact_lines < "$RUNNER_TEMP/artifact.jsonl"; fi
          (( ${#artifact_lines[@]} >= 2 )) && break
          sleep 0.1
        done
        kill -TERM "$(cat "$RUNNER_TEMP/python.pid")" || true
        wait "$group_pid" || true
        wait "$tee_pid"
        printf 'coordinator finished\\n'
        """
        with tempfile.TemporaryDirectory() as directory:
            env = os.environ | {"RUNNER_TEMP": directory, "DIAGNOSTICS": str(Path(__file__).parent / "runner_diagnostics.py")}
            result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=60, check=True)
        lines = result.stdout.splitlines()
        finished = lines.index("coordinator finished")
        samples = [line for line in lines[:finished] if line.startswith("{")]
        self.assertGreaterEqual(len(samples), 2)

    def test_diagnostics_checkout_uses_current_sha_and_builtin_token(self):
        workflow = Path(__file__).parent.parent / ".github/workflows/opencode.yml"
        checkout = workflow.read_text().split("- name: Check out agent-runner diagnostics", 1)[1].split(
            "- name: Move agent-runner diagnostics checkout", 1
        )[0]
        self.assertIn("ref: ${{ github.sha }}", checkout)
        self.assertIn("token: ${{ github.token }}", checkout)
        self.assertNotIn("secrets.BACLUC_AGENT_GITHUB_TOKEN", checkout)

    def test_failure_evidence_steps_are_always_run_and_include_all_evidence(self):
        workflow = Path(__file__).parent.parent / ".github/workflows/opencode.yml"
        contents = workflow.read_text()
        for name in ("Classify coordinator termination", "Stop runner diagnostics", "Stage surviving run evidence", "Upload run evidence", "Emit loop-termination metrics", "Reconcile durable work"):
            step = contents.split(f"- name: {name}", 1)[1].split("- name:", 1)[0]
            self.assertIn("if: always()", step)
        artifact = contents.split("- name: Stage surviving run evidence", 1)[1].split("- name: Upload run evidence", 1)[0]
        for evidence in ("runner-diagnostics.jsonl", "coordinator.out", "opencode-fatal.json", "loop-metrics.json", "termination-metadata.json", "transcripts"):
            self.assertIn(evidence, artifact)

    def test_run_evidence_is_scrubbed_before_upload(self):
        workflow = Path(__file__).parent.parent / ".github/workflows/opencode.yml"
        stage = workflow.read_text().split("- name: Stage surviving run evidence", 1)[1].split("- name: Upload run evidence", 1)[0]
        self.assertIn("scrub_run_evidence.py", stage)

    def test_recovery_push_never_resets_or_suppresses_failed_commits(self):
        workflow = Path(__file__).parent.parent / ".github/workflows/opencode.yml"
        contents = workflow.read_text()
        push = contents.split("- name: Ensure work is pushed", 1)[1].split("- name: Emit loop-termination metrics", 1)[0]
        reconcile = contents.split("- name: Reconcile durable work", 1)[1].split("- name: Ensure work is pushed", 1)[0]
        self.assertNotIn("git checkout -B", push)
        self.assertNotIn('git commit -m "agent-run: automated commit for issue #${ISSUE_NUMBER} (run ${GITHUB_RUN_ID})" || true', push)
        self.assertIn("git checkout -b", push)
        self.assertIn("git push -u origin", push)
        self.assertNotIn("--force", push)
        self.assertNotIn(".preserve", reconcile)
        self.assertIn('if git diff --cached --quiet && [[ "$remote_branch_exists" != true ]] && [[ "$default_branch" == true ]]; then', push)

    def test_coordinator_failure_is_not_masked(self):
        workflow = Path(__file__).parents[1] / ".github/workflows/opencode.yml"
        coordinator = workflow.read_text().split("- name: Run coordinator", 1)[1].split("- name: Fatal guard", 1)[0]
        self.assertIn('exit "$coordinator_status"', coordinator)
        self.assertNotIn("continue-on-error:", coordinator)

    def test_recovery_prompt_requires_an_interrupted_run_and_safe_output_interpolation(self):
        workflow = Path(__file__).parents[1] / ".github/workflows/opencode.yml"
        contents = workflow.read_text()
        recovery = contents.split("- name: Discover interrupted work", 1)[1].split("- name: Validate selected model", 1)[0]
        coordinator = contents.split("- name: Run coordinator", 1)[1].split("- name: Fatal guard", 1)[0]
        termination = contents.split("- name: Classify coordinator termination", 1)[1].split("- name: Update cache on coordinator failure", 1)[0]
        termination_script = termination.split("run: |", 1)[1]
        self.assertIn("keys | length", recovery)
        self.assertIn("context={}", recovery)
        self.assertIn(".original_run_url // \"\"", coordinator)
        self.assertIn("RECOVERY_ORIGINAL_RUN_URL:", termination)
        self.assertIn('recovery_url="${RECOVERY_ORIGINAL_RUN_URL:-}"', termination_script)
        self.assertNotIn("${{ steps.recovery.outputs.original_run_url", termination_script)


if __name__ == "__main__":
    unittest.main()
