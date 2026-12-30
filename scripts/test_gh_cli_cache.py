import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"

FAKE_BACKEND = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

argv = sys.argv[1:]
with Path(os.environ["TEST_LOG"]).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(argv, separators=(",", ":")) + "\n")
state_path = Path(os.environ["TEST_STATE"])
state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
key = json.dumps(argv, separators=(",", ":"))
state[key] = state.get(key, 0) + 1
state_path.write_text(json.dumps(state), encoding="utf-8")
behavior = json.loads(os.environ.get("TEST_BEHAVIOR", "{}"))
behavior_key = json.dumps(argv)
spec = behavior.get(behavior_key, behavior.get(argv[0] if argv else "", {"stdout": "ok\n", "stderr": "", "exit": 0}))
if isinstance(spec, list):
    spec = spec[min(state[key] - 1, len(spec) - 1)]
sys.stdout.write(spec.get("stdout", ""))
sys.stderr.write(spec.get("stderr", ""))
sys.exit(int(spec.get("exit", 0)))
'''


def write_backend(path: Path):
    path.write_text(FAKE_BACKEND, encoding="utf-8")
    path.chmod(0o755)


def read_log(path: Path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def cache_key(argv, repo=""):
    normalized = ["--jq" if arg == "-q" else arg for arg in argv]
    for index, arg in enumerate(normalized[:-1]):
        if index == 0 and arg == "api":
            endpoint = normalized[index + 1]
            endpoint = endpoint.removeprefix("https://api.github.com/").removeprefix("/")
            path, separator, query = endpoint.partition("?")
            if separator:
                normalized[index + 1] = path.rstrip("/") + "?" + "&".join(sorted(query.split("&")))
            else:
                normalized[index + 1] = path.rstrip("/")
    return json.dumps({"repo": repo.strip().lower(), "argv": normalized}, separators=(",", ":"))


class GhCliCacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.backend = self.dir / "backend-gh"
        write_backend(self.backend)
        self.log = self.dir / "log.jsonl"
        self.state = self.dir / "state.json"
        self.runner_temp = self.dir / "runner-temp"
        self.runner_temp.mkdir()
        self.env = os.environ.copy()
        for name in ("ISSUE_REPOSITORY", "GH_CACHE_ISSUE"):
            self.env.pop(name, None)
        self.env.update({
            "TEST_LOG": str(self.log),
            "TEST_STATE": str(self.state),
            "RUNNER_TEMP": str(self.runner_temp),
            "GH_CACHE_TTL_SECONDS": "86400",
        })
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(lambda: sys.path.remove(str(SCRIPTS)) if str(SCRIPTS) in sys.path else None)

    def run_handle(self, argv, behavior=None, env=None):
        e = self.env.copy()
        if env:
            e.update(env)
        e["TEST_BEHAVIOR"] = json.dumps(behavior or {})
        e["GH_CACHE_ARGS"] = json.dumps(argv)
        e["GH_CACHE_BACKEND"] = str(self.backend)
        cmd = ["node", "--experimental-strip-types", str(SCRIPTS / "gh_cli_cache.ts")]
        result = subprocess.run(cmd, cwd=str(self.dir), env=e, capture_output=True, text=True)
        payload = json.loads(result.stdout)
        if not payload.get("handled"):
            result.returncode = 200
            result.stdout = ""
            result.stderr = ""
        else:
            result.returncode = payload["status"]
            result.stdout = base64.b64decode(payload["stdout"]).decode()
            result.stderr = base64.b64decode(payload["stderr"]).decode()
        return result

    def run_finalize(self):
        env = self.env.copy()
        env["GH_CACHE_FINALIZE"] = "1"
        env["GH_CACHE_BACKEND"] = str(self.backend)
        result = subprocess.run(
            ["node", "--experimental-strip-types", str(SCRIPTS / "gh_cli_cache.ts")],
            cwd=str(self.dir), env=env, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def snapshot_path(self, runner_temp=None):
        return Path(runner_temp or self.runner_temp) / "gh-cli-cache" / "snapshot.json"

    def load_local_cache(self):
        path = self.snapshot_path()
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def test_cacheable_read_works_without_issue_configuration(self):
        argv = ["api", "repos/bacluc-agent/agent-todo/issues/579", "--jq", ".body"]
        result = self.run_handle(argv, {json.dumps(argv): {"stdout": "hello\n", "exit": 0}})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "hello\n")
        self.assertEqual(read_log(self.log), [argv])
        self.assertTrue(self.snapshot_path().exists())

    def test_restored_snapshot_serves_second_run_without_backend_call(self):
        argv = ["api", "repos/bacluc-agent/agent-todo/issues/579", "--jq", ".body"]
        behavior = {json.dumps(argv): {"stdout": "restored\n", "exit": 0}}
        first = self.run_handle(argv, behavior)
        self.assertEqual(first.stdout, "restored\n")

        second_runner_temp = self.dir / "second-run-temp"
        shutil.copytree(self.runner_temp / "gh-cli-cache", second_runner_temp / "gh-cli-cache")
        second = self.run_handle(argv, behavior, {"RUNNER_TEMP": str(second_runner_temp)})

        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(second.stdout, "restored\n")
        self.assertEqual(read_log(self.log), [argv])

    def test_expired_entry_refreshes_and_updates_snapshot(self):
        argv = ["issue", "view", "579", "-R", "bacluc-agent/agent-todo", "--json", "body", "--jq", ".body"]
        behavior = {json.dumps(argv): [
            {"stdout": "old\n", "exit": 0},
            {"stdout": "new\n", "exit": 0},
        ]}
        self.assertEqual(self.run_handle(argv, behavior).stdout, "old\n")
        local = self.load_local_cache()
        for entry in local.values():
            entry["cached_at"] = "2000-01-01T00:00:00Z"
        self.snapshot_path().write_text(json.dumps(local), encoding="utf-8")

        refreshed = self.run_handle(argv, behavior)
        self.assertEqual(refreshed.returncode, 0, refreshed.stderr)
        self.assertEqual(refreshed.stdout, "new\n")
        self.assertEqual(read_log(self.log).count(argv), 2)
        self.assertIn("new\n", [entry["stdout"] for entry in self.load_local_cache().values()])

    def test_backend_failure_serves_stale_snapshot_entry(self):
        argv = ["pr", "view", "12", "-R", "bacluc-agent-org/agent-runner", "--json", "title", "--jq", ".title"]
        behavior = {json.dumps(argv): [
            {"stdout": "cached title\n", "exit": 0},
            {"stdout": "", "stderr": "rate limited\n", "exit": 1},
        ]}
        self.assertEqual(self.run_handle(argv, behavior).stdout, "cached title\n")
        local = self.load_local_cache()
        for entry in local.values():
            entry["cached_at"] = "2000-01-01T00:00:00Z"
        self.snapshot_path().write_text(json.dumps(local), encoding="utf-8")

        stale = self.run_handle(argv, behavior)
        self.assertEqual(stale.returncode, 0, stale.stderr)
        self.assertEqual(stale.stdout, "cached title\n")
        self.assertEqual(read_log(self.log).count(argv), 2)

    def test_large_response_is_cached_without_eviction(self):
        argv = ["api", "repos/o/r/issues/1", "--jq", ".body"]
        body = "x" * 70000
        behavior = {json.dumps(argv): {"stdout": body, "exit": 0}}
        first = self.run_handle(argv, behavior)
        self.assertEqual(first.stdout, body)
        self.assertGreater(self.snapshot_path().stat().st_size, 65536)

        second = self.run_handle(argv, behavior)
        self.assertEqual(second.stdout, body)
        self.assertEqual(read_log(self.log), [argv])

    def test_mutation_seed_finalize_purges_affected_entries_and_keeps_unrelated(self):
        resource = ["api", "repos/o/r/issues/1", "--jq", ".body"]
        issue_list = ["issue", "list", "-R", "o/r", "--json", "number,title"]
        comment_list = ["api", "repos/o/r/issues/1/comments"]
        unrelated = ["api", "repos/o/r/issues/2", "--jq", ".body"]
        legacy_resource = ["api", "repos/o/r/issues/3", "--jq", ".body"]
        edit = ["api", "-X", "PATCH", "repos/o/r/issues/1", "-f", "body=updated"]
        create_comment = ["api", "-X", "POST", "repos/o/r/issues/1/comments", "-f", "body=comment"]
        behavior = {
            json.dumps(resource): [
                {"stdout": "old\n", "exit": 0},
                {"stdout": "fresh\n", "exit": 0},
            ],
            json.dumps(issue_list): [
                {"stdout": "list-before\n", "exit": 0},
                {"stdout": "list-after-edit\n", "exit": 0},
                {"stdout": "list-after-finalize\n", "exit": 0},
            ],
            json.dumps(comment_list): [
                {"stdout": "comments-before\n", "exit": 0},
                {"stdout": "comments-after-create\n", "exit": 0},
                {"stdout": "comments-after-finalize\n", "exit": 0},
            ],
            json.dumps(unrelated): {"stdout": "unrelated\n", "exit": 0},
            json.dumps(edit): {"stdout": "updated\n", "exit": 0},
            json.dumps(create_comment): {"stdout": "created\n", "exit": 0},
        }
        for argv in (resource, issue_list, comment_list, unrelated, legacy_resource):
            self.assertEqual(self.run_handle(argv, behavior).returncode, 0)
        self.assertEqual(self.run_handle(edit, behavior).returncode, 0)
        self.assertEqual(self.run_handle(resource, behavior).stdout, "updated\n")
        self.assertEqual(read_log(self.log).count(resource), 1)
        self.assertEqual(self.run_handle(create_comment, behavior).returncode, 0)
        self.assertEqual(self.run_handle(issue_list, behavior).stdout, "list-after-edit\n")
        self.assertEqual(self.run_handle(comment_list, behavior).stdout, "comments-after-create\n")
        journal_path = self.runner_temp / "gh-cli-cache" / "mutations.jsonl"
        with journal_path.open("a", encoding="utf-8") as journal:
            journal.write(json.dumps({
                "mutation": {"kind": "issue_update", "owner": "o", "repo": "r", "number": "3", "resource": "issue"},
                "baseline": "legacy snapshot fingerprint",
            }) + "\n")
            journal.write("not a journal record\n")

        self.run_finalize()

        self.assertFalse((self.runner_temp / "gh-cli-cache" / "mutations.jsonl").exists())
        snapshot = self.load_local_cache()
        keys = snapshot.keys()
        self.assertNotIn(cache_key(resource), keys)
        self.assertNotIn(cache_key(issue_list), keys)
        self.assertNotIn(cache_key(comment_list), keys)
        self.assertNotIn(cache_key(legacy_resource), keys)
        self.assertIn(cache_key(unrelated), keys)
        self.assertEqual(self.run_handle(resource, behavior).stdout, "fresh\n")
        self.assertEqual(self.run_handle(issue_list, behavior).stdout, "list-after-finalize\n")
        self.assertEqual(self.run_handle(comment_list, behavior).stdout, "comments-after-finalize\n")
        self.assertEqual(self.run_handle(unrelated, behavior).stdout, "unrelated\n")
        self.assertEqual(read_log(self.log).count(unrelated), 1)

    def test_pr_patch_invalidates_exact_pull_resource(self):
        read = ["api", "repos/bacluc-agent-org/agent-runner/pulls/210", "--jq", ".title"]
        patch = ["api", "--method=PATCH", "repos/bacluc-agent-org/agent-runner/pulls/210", "-f", "title=new"]
        behavior = {
            json.dumps(read): [{"stdout": "old\n", "exit": 0}, {"stdout": "new\n", "exit": 0}],
            json.dumps(patch): {"stdout": "ok\n", "exit": 0},
        }
        self.assertEqual(self.run_handle(read, behavior).stdout, "old\n")
        self.assertEqual(self.run_handle(patch, behavior).returncode, 0)
        self.assertEqual(self.run_handle(read, behavior).stdout, "new\n")

    def test_comment_edit_seeds_comment_and_invalidates_lists_through_finalize(self):
        comment = ["api", "repos/o/r/issues/comments/42", "--jq", ".body"]
        issue_comments = ["api", "repos/o/r/issues/7/comments?per_page=100"]
        repo_comments = ["api", "repos/o/r/issues/comments?per_page=100"]
        unrelated = ["api", "repos/o/other/issues/7/comments?per_page=100"]
        edit = ["api", "-X", "PATCH", "repos/o/r/issues/comments/42", "-f", "body=edited"]
        behavior = {
            json.dumps(comment): [
                {"stdout": "old comment\n", "exit": 0},
                {"stdout": "fresh comment\n", "exit": 0},
            ],
            json.dumps(issue_comments): [
                {"stdout": "issue comments before\n", "exit": 0},
                {"stdout": "issue comments after edit\n", "exit": 0},
                {"stdout": "issue comments after finalize\n", "exit": 0},
            ],
            json.dumps(repo_comments): [
                {"stdout": "repo comments before\n", "exit": 0},
                {"stdout": "repo comments after edit\n", "exit": 0},
                {"stdout": "repo comments after finalize\n", "exit": 0},
            ],
            json.dumps(unrelated): {"stdout": "unrelated comments\n", "exit": 0},
            json.dumps(edit): {"stdout": "edited\n", "exit": 0},
        }
        for argv in (comment, issue_comments, repo_comments, unrelated):
            self.assertEqual(self.run_handle(argv, behavior).returncode, 0)

        self.assertEqual(self.run_handle(edit, behavior).returncode, 0)
        self.assertEqual(self.run_handle(comment, behavior).stdout, "edited\n")
        self.assertEqual(self.run_handle(issue_comments, behavior).stdout, "issue comments after edit\n")
        self.assertEqual(self.run_handle(repo_comments, behavior).stdout, "repo comments after edit\n")
        self.assertEqual(read_log(self.log).count(comment), 1)
        self.assertEqual(read_log(self.log).count(issue_comments), 2)
        self.assertEqual(read_log(self.log).count(repo_comments), 2)
        self.assertEqual(self.run_handle(unrelated, behavior).stdout, "unrelated comments\n")

        self.run_finalize()

        snapshot = self.load_local_cache()
        self.assertNotIn(cache_key(comment), snapshot)
        self.assertNotIn(cache_key(issue_comments), snapshot)
        self.assertNotIn(cache_key(repo_comments), snapshot)
        self.assertIn(cache_key(unrelated), snapshot)
        self.assertEqual(self.run_handle(comment, behavior).stdout, "fresh comment\n")
        self.assertEqual(self.run_handle(issue_comments, behavior).stdout, "issue comments after finalize\n")
        self.assertEqual(self.run_handle(repo_comments, behavior).stdout, "repo comments after finalize\n")
        self.assertEqual(self.run_handle(unrelated, behavior).stdout, "unrelated comments\n")
        self.assertEqual(read_log(self.log).count(comment), 2)
        self.assertEqual(read_log(self.log).count(issue_comments), 3)
        self.assertEqual(read_log(self.log).count(repo_comments), 3)
        self.assertFalse((self.runner_temp / "gh-cli-cache" / "mutations.jsonl").exists())

    def test_header_mutation_seeds_then_finalizes_without_persisting_request_args(self):
        resource = ["api", "repos/o/r/issues/1", "--jq", ".body"]
        mutation = [
            "api", "-X", "PATCH", "repos/o/r/issues/1", "-H", "X-Request-ID: test-request",
            "-f", "body=updated",
        ]
        behavior = {
            json.dumps(resource): [
                {"stdout": "old\n", "exit": 0},
                {"stdout": "fresh\n", "exit": 0},
            ],
            json.dumps(mutation): {"stdout": "updated\n", "exit": 0},
        }
        self.assertEqual(self.run_handle(resource, behavior).stdout, "old\n")

        updated = self.run_handle(mutation, behavior)
        self.assertEqual(updated.returncode, 0, updated.stderr)
        self.assertEqual(self.run_handle(resource, behavior).stdout, "updated\n")
        self.assertEqual(read_log(self.log).count(resource), 1)

        snapshot = self.load_local_cache()
        self.assertEqual(list(snapshot), [cache_key(resource)])
        self.assertEqual(snapshot[cache_key(resource)]["stdout"], "updated\n")
        journal_path = self.runner_temp / "gh-cli-cache" / "mutations.jsonl"
        journal = [json.loads(line) for line in journal_path.read_text().splitlines()]
        self.assertEqual(len(journal), 1)
        self.assertEqual(
            journal[0]["mutation"],
            {"kind": "issue_update", "owner": "o", "repo": "r", "number": "1"},
        )
        self.assertNotIn("argv", journal[0])

        self.run_finalize()

        self.assertNotIn(cache_key(resource), self.load_local_cache())
        self.assertFalse(journal_path.exists())
        self.assertEqual(self.run_handle(resource, behavior).stdout, "fresh\n")
        self.assertEqual(read_log(self.log).count(resource), 2)

    def test_issue_update_does_not_seed_subresources(self):
        body = ["api", "repos/o/r/issues/1", "--jq", ".body"]
        events = ["api", "repos/o/r/issues/1/events", "--jq", ".[0].event"]
        edit = ["api", "-X", "PATCH", "repos/o/r/issues/1", "-f", "body=updated"]
        behavior = {
            json.dumps(body): {"stdout": "old-body\n", "exit": 0},
            json.dumps(events): {"stdout": "opened\n", "exit": 0},
            json.dumps(edit): {"stdout": "ok\n", "exit": 0},
        }
        self.run_handle(body, behavior)
        self.run_handle(events, behavior)
        self.run_handle(edit, behavior)
        self.assertEqual(self.run_handle(events, behavior).stdout, "opened\n")
        self.assertEqual(read_log(self.log).count(events), 1)

    def test_body_file_does_not_seed_filename(self):
        body = ["api", "repos/o/r/issues/1", "--jq", ".body"]
        edit = ["api", "-X", "PATCH", "repos/o/r/issues/1", "-F", "body=@payload.txt"]
        behavior = {
            json.dumps(body): [{"stdout": "old\n", "exit": 0}, {"stdout": "fresh\n", "exit": 0}],
            json.dumps(edit): {"stdout": "ok\n", "exit": 0},
        }
        self.run_handle(body, behavior)
        self.run_handle(edit, behavior)
        self.assertEqual(self.run_handle(body, behavior).stdout, "fresh\n")

    def test_equivalent_key_forms_share_one_entry(self):
        argv_a = ["api", "https://api.github.com/repos/bacluc-agent/agent-todo/issues/579?b=2&a=1", "--jq", ".body"]
        argv_b = ["api", "repos/bacluc-agent/agent-todo/issues/579?a=1&b=2", "-q", ".body"]
        behavior = {json.dumps(argv_a): {"stdout": "same\n", "exit": 0}}
        self.assertEqual(self.run_handle(argv_a, behavior).stdout, "same\n")
        self.assertEqual(self.run_handle(argv_b, {}).stdout, "same\n")
        self.assertEqual(read_log(self.log), [argv_a])

    def test_non_cacheable_commands_and_graphql_are_not_handled(self):
        cases = [
            ["auth", "status"],
            ["pr", "create", "-R", "bacluc-agent-org/agent-runner", "--title", "t"],
            ["api", "graphql", "-f", "query=query { viewer { login } }"],
            ["api", "repos/o/r/issues", "-f", "title=x"],
            ["api", "repos/o/r/pulls", "--method=POST"],
            ["api", "repos/o/r/pulls", "-Ftitle=test"],
            ["api", "repos/o/r/issues/1", "-X", "DELETE"],
        ]
        for argv in cases:
            result = self.run_handle(argv)
            self.assertEqual(result.returncode, 200, argv)
        self.assertEqual(read_log(self.log), [])

    def test_stdin_body_bypasses_cache(self):
        argv = ["api", "repos/o/r/issues/1", "--input", "-"]
        result = self.run_handle(argv)
        self.assertEqual(result.returncode, 200, result.stderr)
        self.assertEqual(read_log(self.log), [])

    def test_malformed_snapshot_record_is_not_served(self):
        argv = ["api", "repos/o/r/issues/1", "--jq", ".body"]
        self.snapshot_path().parent.mkdir(parents=True, exist_ok=True)
        self.snapshot_path().write_text(json.dumps({
            cache_key(argv): {"stdout": "bad", "returncode": 0, "cached_at": "not-a-date", "ttl_seconds": 86400},
            "not-json": {"stdout": "ignored", "returncode": 0, "cached_at": "2026-01-01T00:00:00Z", "ttl_seconds": 86400},
        }), encoding="utf-8")
        result = self.run_handle(argv, {json.dumps(argv): {"stdout": "live\n", "exit": 1}})
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "live\n")
        self.assertEqual(read_log(self.log), [argv])


if __name__ == "__main__":
    unittest.main()
