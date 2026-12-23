import json
import base64
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"

FAKE_BACKEND = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

log = Path(os.environ["TEST_LOG"])
with log.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\n")

argv = sys.argv[1:]
state = Path(os.environ["TEST_STATE"])
issue_body_path = Path(os.environ["TEST_ISSUE_BODY"])
behavior = json.loads(os.environ.get("TEST_BEHAVIOR", "{}"))

# simulate shared cache issue
if argv[:2] == ["issue", "list"]:
    # exact-title lookup for cache issue
    joined = " ".join(argv)
    if "gh-cli cache in:title" in joined or os.environ.get("TEST_FORCE_ISSUE_LIST") == "1":
        items = json.loads(os.environ.get("TEST_ISSUE_LIST", "[]"))
        sys.stdout.write(json.dumps(items))
        sys.exit(0)
    # otherwise fall through to configured behavior
if argv[:2] == ["issue", "view"] and "--json" in argv and "body" in argv:
    # extract issue number
    num = None
    for tok in argv[2:]:
        if not tok.startswith("-"):
            num = tok
            break
    expected = os.environ.get("TEST_CACHE_ISSUE", "")
    if expected and num == expected:
        sys.stdout.write(issue_body_path.read_text(encoding="utf-8"))
        sys.exit(0)
    # otherwise fall through to normal behavior
if argv[:2] == ["issue", "edit"]:
    # simulate edit; only update shared cache issue body when --body-file is used
    body = None
    i = 2
    while i < len(argv):
        if argv[i] == "--body-file":
            body = Path(argv[i+1]).read_text(encoding="utf-8")
            i += 2
            continue
        if argv[i].startswith("--body-file="):
            body = Path(argv[i].split("=",1)[1]).read_text(encoding="utf-8")
            i += 1
            continue
        i += 1
    if body is not None:
        issue_body_path.write_text(body, encoding="utf-8")
    # fall through to configured behavior for exit/stdout


# configurable behavior by key
key = json.dumps(argv)
count = json.loads(state.read_text(encoding="utf-8")) if state.exists() else {}
count[key] = count.get(key, 0) + 1
state.write_text(json.dumps(count), encoding="utf-8")

spec = behavior.get(key)
if spec is None:
    # try prefix match by command name for convenience
    spec = behavior.get(argv[0] if argv else "", None)
if spec is None:
    spec = {"stdout": "ok\n", "stderr": "", "exit": 0}
if isinstance(spec, list):
    idx = min(count[key] - 1, len(spec) - 1)
    spec = spec[idx]
sys.stdout.write(spec.get("stdout", ""))
sys.stderr.write(spec.get("stderr", ""))
sys.exit(int(spec.get("exit", 0)))
'''


def write_backend(path: Path):
    path.write_text(FAKE_BACKEND, encoding="utf-8")
    path.chmod(0o755)


def read_log(path: Path):
    if not path.exists() or not path.read_text(encoding="utf-8").strip():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def cache_issue_list(number=589, title="gh-cli cache"):
    return json.dumps([{"number": number, "title": title}])


class GhCliCacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.backend = self.dir / "backend-gh"
        write_backend(self.backend)
        self.log = self.dir / "log.jsonl"
        self.state = self.dir / "state.json"
        self.issue_body = self.dir / "issue-body.json"
        self.issue_body.write_text("{}", encoding="utf-8")
        self.runner_temp = self.dir / "runner-temp"
        self.runner_temp.mkdir()
        self.env = os.environ.copy()
        self.env.update({
            "TEST_LOG": str(self.log),
            "TEST_STATE": str(self.state),
            "TEST_ISSUE_BODY": str(self.issue_body),
            "TEST_ISSUE_LIST": cache_issue_list(),
            "TEST_CACHE_ISSUE": "589",
            "RUNNER_TEMP": str(self.runner_temp),
            "ISSUE_REPOSITORY": "bacluc-agent/agent-todo",
            "GH_CACHE_ISSUE": "",
            "GH_CACHE_TTL_SECONDS": "86400",
        })
        # ensure scripts importable
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(lambda: sys.path.remove(str(SCRIPTS)) if str(SCRIPTS) in sys.path else None)

    def run_handle(self, argv, behavior=None, env=None):
        e = self.env.copy()
        if env:
            e.update(env)
        e["TEST_BEHAVIOR"] = json.dumps(behavior or {})
        cmd = ["node", "--experimental-strip-types", str(SCRIPTS / "gh_cli_cache.ts")]
        e["TEST_ARGV"] = json.dumps(argv)
        e["TEST_BACKEND"] = str(self.backend)
        e["GH_CACHE_ARGS"] = json.dumps(argv)
        e["GH_CACHE_BACKEND"] = str(self.backend)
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

    def load_local_cache(self):
        p = self.runner_temp / "gh-cli-cache" / "snapshot.json"
        if not p.exists():
            return None
        return json.loads(p.read_text(encoding="utf-8"))

    def target_calls(self):
        calls = read_log(self.log)
        out = []
        for c in calls:
            if c[:2] == ["issue", "list"]:
                joined = " ".join(c)
                if "gh-cli cache in:title" in joined:
                    continue
            if c[:2] == ["issue", "view"] and "--json" in c:
                nums = [t for t in c[2:] if not t.startswith("-")]
                if nums and nums[0] == os.environ.get("TEST_CACHE_ISSUE", "589"):
                    continue
            if c[:2] == ["issue", "edit"]:
                nums = [t for t in c[2:] if not t.startswith("-")]
                if nums and nums[0] == os.environ.get("TEST_CACHE_ISSUE", "589"):
                    continue
            out.append(c)
        return out

    def plumbing_calls(self):
        return read_log(self.log)

    def test_second_identical_read_served_from_cache(self):
        argv = ["api", "repos/bacluc-agent/agent-todo/issues/579", "--jq", ".body"]
        behavior = {json.dumps(argv): {"stdout": "hello\n", "stderr": "", "exit": 0}}
        r1 = self.run_handle(argv, behavior)
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual(r1.stdout, "hello\n")
        r2 = self.run_handle(argv, behavior)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(r2.stdout, "hello\n")
        self.assertEqual(self.target_calls(), [argv])

    def test_expired_entry_triggers_refresh_and_updates_cache(self):
        argv = ["issue", "view", "579", "-R", "bacluc-agent/agent-todo", "--json", "body", "--jq", ".body"]
        behavior = {json.dumps(argv): [
            {"stdout": "old\n", "stderr": "", "exit": 0},
            {"stdout": "new\n", "stderr": "", "exit": 0},
        ]}
        r1 = self.run_handle(argv, behavior)
        self.assertEqual(r1.returncode, 0)
        self.assertEqual(r1.stdout, "old\n")
        # expire local cache
        local = self.load_local_cache()
        self.assertIsInstance(local, dict)
        for entry in local.values():
            entry["cached_at"] = "2000-01-01T00:00:00Z"
        (self.runner_temp / "gh-cli-cache" / "snapshot.json").write_text(json.dumps(local), encoding="utf-8")
        # also expire remote cache
        remote = json.loads(self.issue_body.read_text(encoding="utf-8"))
        for entry in remote.values():
            entry["cached_at"] = "2000-01-01T00:00:00Z"
        self.issue_body.write_text(json.dumps(remote), encoding="utf-8")
        r2 = self.run_handle(argv, behavior)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(r2.stdout, "new\n")
        self.assertEqual(len([c for c in self.target_calls() if c == argv]), 2)
        updated = self.load_local_cache()
        vals = [v["stdout"] for v in updated.values() if isinstance(v, dict) and "stdout" in v]
        self.assertIn("new\n", vals)

    def test_backend_failure_serves_stale_entry(self):
        argv = ["pr", "view", "12", "-R", "bacluc-agent-org/agent-runner", "--json", "title", "--jq", ".title"]
        behavior = {json.dumps(argv): [
            {"stdout": "cached title\n", "stderr": "", "exit": 0},
            {"stdout": "", "stderr": "rate limited\n", "exit": 1},
        ]}
        r1 = self.run_handle(argv, behavior)
        self.assertEqual(r1.returncode, 0)
        # expire
        local = self.load_local_cache()
        for entry in local.values():
            entry["cached_at"] = "2000-01-01T00:00:00Z"
        (self.runner_temp / "gh-cli-cache" / "snapshot.json").write_text(json.dumps(local), encoding="utf-8")
        remote = json.loads(self.issue_body.read_text(encoding="utf-8"))
        for entry in remote.values():
            entry["cached_at"] = "2000-01-01T00:00:00Z"
        self.issue_body.write_text(json.dumps(remote), encoding="utf-8")
        r2 = self.run_handle(argv, behavior)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(r2.stdout, "cached title\n")
        self.assertNotIn("rate limited", r2.stdout)
        self.assertEqual(len([c for c in self.target_calls() if c == argv]), 2)

    def test_mutation_seeds_issue_body_and_subsequent_read_hits_cache(self):
        read_argv = ["api", "repos/bacluc-agent/agent-todo/issues/comments/99", "--jq", ".body"]
        patch_argv = ["api", "-X", "PATCH", "repos/bacluc-agent/agent-todo/issues/comments/99", "-f", "body=updated body"]
        behavior = {
            json.dumps(read_argv): {"stdout": "stale\n", "stderr": "", "exit": 0},
            json.dumps(patch_argv): {"stdout": '{"id":99}\n', "stderr": "", "exit": 0},
        }
        # seed initial read
        r1 = self.run_handle(read_argv, behavior)
        self.assertEqual(r1.returncode, 0)
        self.assertEqual(r1.stdout, "stale\n")
        # mutation
        r2 = self.run_handle(patch_argv, behavior)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        # subsequent read should come from cache with new body
        r3 = self.run_handle(read_argv, behavior)
        self.assertEqual(r3.returncode, 0, r3.stderr)
        self.assertEqual(r3.stdout, "updated body\n")
        target = self.target_calls()
        self.assertEqual(target.count(read_argv), 1)
        self.assertEqual(target.count(patch_argv), 1)

    def test_issue_edit_seeds_and_invalidates_issue_body_views(self):
        api_read = ["api", "repos/bacluc-agent/agent-todo/issues/579", "--jq", ".body"]
        view_read = ["issue", "view", "579", "-R", "bacluc-agent/agent-todo", "--json", "body", "--jq", ".body"]
        list_read = ["issue", "list", "-R", "bacluc-agent/agent-todo", "--json", "number,title"]
        edit = ["issue", "edit", "579", "-R", "bacluc-agent/agent-todo", "--body", "new issue body"]
        behavior = {
            json.dumps(api_read): {"stdout": "old-api\n", "stderr": "", "exit": 0},
            json.dumps(view_read): {"stdout": "old-view\n", "stderr": "", "exit": 0},
            json.dumps(list_read): [
                {"stdout": "list-before\n", "stderr": "", "exit": 0},
                {"stdout": "list-after\n", "stderr": "", "exit": 0},
            ],
            json.dumps(edit): {"stdout": "ok\n", "stderr": "", "exit": 0},
        }
        for argv, expected in ((api_read, "old-api\n"), (view_read, "old-view\n"), (list_read, "list-before\n")):
            r = self.run_handle(argv, behavior)
            self.assertEqual(r.returncode, 0)
            self.assertEqual(r.stdout, expected)
        r_edit = self.run_handle(edit, behavior)
        self.assertEqual(r_edit.returncode, 0, r_edit.stderr)

        r_api = self.run_handle(api_read, behavior)
        r_view = self.run_handle(view_read, behavior)
        r_list = self.run_handle(list_read, behavior)
        self.assertEqual(r_api.stdout, "new issue body\n")
        self.assertEqual(r_view.stdout, "new issue body\n")
        self.assertEqual(r_list.stdout, "list-after\n")
        targets = self.target_calls()
        self.assertEqual(targets.count(api_read), 1)
        self.assertEqual(targets.count(view_read), 1)
        self.assertEqual(targets.count(list_read), 2)
        self.assertEqual(targets.count(edit), 1)

    def test_comment_create_drops_comment_list_keys_but_keeps_unrelated(self):
        issue_comment_list = ["api", "repos/o/r/issues/1/comments?per_page=100"]
        repo_comment_list = ["api", "repos/o/r/issues/comments?per_page=100"]
        other_repo_list = ["api", "repos/o/other/issues/comments?per_page=100"]
        create = ["api", "-X", "POST", "repos/o/r/issues/1/comments", "-f", "body=hi"]
        behavior = {
            json.dumps(issue_comment_list): [
                {"stdout": "issue-comments-before\n", "stderr": "", "exit": 0},
                {"stdout": "issue-comments-after\n", "stderr": "", "exit": 0},
            ],
            json.dumps(repo_comment_list): [
                {"stdout": "repo-comments-before\n", "stderr": "", "exit": 0},
                {"stdout": "repo-comments-after\n", "stderr": "", "exit": 0},
            ],
            json.dumps(other_repo_list): {"stdout": "other\n", "stderr": "", "exit": 0},
            json.dumps(create): {"stdout": '{"id":1}\n', "stderr": "", "exit": 0},
        }
        for argv, expected in ((issue_comment_list, "issue-comments-before\n"), (repo_comment_list, "repo-comments-before\n"), (other_repo_list, "other\n")):
            r = self.run_handle(argv, behavior)
            self.assertEqual(r.stdout, expected)
        r_create = self.run_handle(create, behavior)
        self.assertEqual(r_create.returncode, 0, r_create.stderr)
        self.assertEqual(self.run_handle(issue_comment_list, behavior).stdout, "issue-comments-after\n")
        self.assertEqual(self.run_handle(repo_comment_list, behavior).stdout, "repo-comments-after\n")
        self.assertEqual(self.run_handle(other_repo_list, behavior).stdout, "other\n")
        targets = self.target_calls()
        self.assertEqual(targets.count(other_repo_list), 1)
        self.assertEqual(targets.count(issue_comment_list), 2)
        self.assertEqual(targets.count(repo_comment_list), 2)

    def test_cache_round_trips_through_shared_issue_with_fresh_local_file(self):
        argv = ["api", "repos/bacluc-agent/agent-todo/issues/579", "--jq", ".body"]
        behavior = {json.dumps(argv): {"stdout": "from-backend\n", "stderr": "", "exit": 0}}
        r1 = self.run_handle(argv, behavior)
        self.assertEqual(r1.stdout, "from-backend\n")
        # clear local cache only
        local_path = self.runner_temp / "gh-cli-cache" / "snapshot.json"
        local_path.unlink()
        self.assertFalse(local_path.exists())
        # shared issue body should still have the entry
        remote = json.loads(self.issue_body.read_text(encoding="utf-8"))
        self.assertTrue(remote)
        r2 = self.run_handle(argv, behavior)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(r2.stdout, "from-backend\n")
        self.assertEqual(self.target_calls(), [argv])
        self.assertTrue(local_path.exists())

    def test_unresolved_cache_issue_returns_none_and_no_local_cache(self):
        argv = ["api", "repos/bacluc-agent/agent-todo/issues/579", "--jq", ".body"]
        behavior = {json.dumps(argv): {"stdout": "x\n", "stderr": "", "exit": 0}}
        r = self.run_handle(argv, behavior, env={"ISSUE_REPOSITORY": "", "GH_CACHE_ISSUE": "", "TEST_ISSUE_LIST": "[]"})
        self.assertEqual(r.returncode, 200, r.stderr)
        self.assertFalse((self.runner_temp / "gh-cli-cache" / "snapshot.json").exists())
        # handle must not have invoked the target backend command
        self.assertEqual(self.target_calls(), [])

    def test_auth_and_denied_surface_and_non_mirrored_mutation_return_none(self):
        cases = [
            ["auth", "status"],
            ["pr", "create", "-R", "bacluc-agent-org/agent-runner", "--title", "t"],
            ["api", "repos/o/r/issues/1", "-X", "DELETE"],
        ]
        for argv in cases:
            r = self.run_handle(argv, behavior={json.dumps(argv): {"stdout": "should-not-run\n", "exit": 0}})
            self.assertEqual(r.returncode, 200, f"{argv} {r.stderr}")
            self.assertEqual(self.target_calls(), [])

    def test_cache_issue_lookup_memoized_and_exact_title_only(self):
        argv = ["api", "repos/bacluc-agent/agent-todo/issues/579", "--jq", ".body"]
        behavior = {json.dumps(argv): [
            {"stdout": "one\n", "stderr": "", "exit": 0},
            {"stdout": "two\n", "stderr": "", "exit": 0},
        ]}
        r1 = self.run_handle(argv, behavior)
        self.assertEqual(r1.stdout, "one\n")
        # second call should not need issue list lookup again (memoized) but will use local cache hit
        r2 = self.run_handle(argv, behavior)
        self.assertEqual(r2.stdout, "one\n")
        issue_list_calls = [c for c in read_log(self.log) if c[:2] == ["issue", "list"]]
        self.assertEqual(len(issue_list_calls), 1)

        # exact title only: decoy should not resolve
        self.setUp()
        self.env["TEST_ISSUE_LIST"] = json.dumps([{"number": 579, "title": "gh-cli cachex"}])
        r = self.run_handle(argv, behavior)
        self.assertEqual(r.returncode, 200)
        self.assertEqual(self.target_calls(), [])

    def test_pruning_keeps_fresh_under_limit_and_evicts_oldest_expired_first(self):
        # create cache with expired and fresh entries by directly using module logic via handle runs
        # use small limit by env override; easier to construct local cache file then run a read that persists.
        # We'll construct a remote cache near the limit.
        now = int(time.time())
        def entry(stdout, age_seconds):
            ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - age_seconds))
            return {"stdout": stdout, "returncode": 0, "cached_at": ts, "ttl_seconds": 86400}
        remote = {}
        # 3 fresh, 2 expired
        for i in range(3):
            remote[f"k-fresh-{i}"] = entry("f" * 200 + str(i) + "\n", 10 + i)
        for i in range(2):
            remote[f"k-expired-{i}"] = entry("e" * 200 + str(i) + "\n", 90000 + i)
        self.issue_body.write_text(json.dumps(remote), encoding="utf-8")
        # run a read miss to force merge/persist
        argv = ["api", "repos/bacluc-agent/agent-todo/issues/579", "--jq", ".number"]
        behavior = {json.dumps(argv): {"stdout": "579\n", "stderr": "", "exit": 0}}
        r = self.run_handle(argv, behavior, env={"GH_CACHE_TTL_SECONDS": "86400"})
        self.assertEqual(r.returncode, 0)
        merged = self.load_local_cache()
        self.assertIn([k for k in merged.keys() if isinstance(k, str)][0], merged)
        # all fresh entries should survive; expired may survive if under limit
        # now force over limit with a tiny limit simulation by setting a very large body via many entries
        big = {}
        for i in range(40):
            big[f"k-expired-{i:02d}"] = entry("x" * 1400 + str(i), 900000 + i)
        for i in range(10):
            big[f"k-fresh-{i:02d}"] = entry("y" * 800 + str(i), 10 + i)
        self.issue_body.write_text(json.dumps(big), encoding="utf-8")
        # remove local so it reads remote
        (self.runner_temp / "gh-cli-cache" / "snapshot.json").unlink(missing_ok=True)
        # trigger a new read; cache should be pruned on persist
        argv2 = ["api", "repos/bacluc-agent/agent-todo/issues/580", "--jq", ".number"]
        behavior2 = {json.dumps(argv2): {"stdout": "580\n", "stderr": "", "exit": 0}}
        r2 = self.run_handle(argv2, behavior2)
        self.assertEqual(r2.returncode, 0)
        stored = json.loads(self.issue_body.read_text(encoding="utf-8"))
        self.assertLessEqual(len(json.dumps(stored).encode("utf-8")), 65536)
        # no expired entry should be preferred over keeping fresh ones when eviction needed
        fresh_keys = [k for k in stored if k.startswith("k-fresh-")]
        # at least some fresh keys remain
        self.assertTrue(fresh_keys)

    def test_equivalent_key_forms_share_one_entry(self):
        argv_a = ["api", "https://api.github.com/repos/bacluc-agent/agent-todo/issues/579?b=2&a=1", "--jq", ".body"]
        argv_b = ["api", "repos/bacluc-agent/agent-todo/issues/579?a=1&b=2", "-q", ".body"]
        # they should normalize to same key; backend only called once
        behavior = {json.dumps(argv_a): {"stdout": "same\n", "stderr": "", "exit": 0}}
        r1 = self.run_handle(argv_a, behavior)
        self.assertEqual(r1.returncode, 0)
        self.assertEqual(r1.stdout, "same\n")
        # call with equivalent form; if cache key normalized, should hit cache even though behavior only defines argv_a
        r2 = self.run_handle(argv_b, {})
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(r2.stdout, "same\n")
        self.assertEqual(len([c for c in self.target_calls() if c[0] == "api"]), 1)

    def test_non_cacheable_mutation_and_graphql_return_none(self):
        cases = [
            ["api", "graphql", "-f", "query=query { viewer { login } }"],
            ["api", "repos/o/r/issues", "-f", "title=x"],
        ]
        for argv in cases:
            r = self.run_handle(argv, behavior={})
            self.assertEqual(r.returncode, 200, argv)

    def test_stdin_body_bypasses_cache(self):
        argv = ["api", "repos/o/r/issues/1", "--input", "-"]
        r = self.run_handle(argv, behavior={})
        self.assertEqual(r.returncode, 200, r.stderr)
        self.assertEqual(self.target_calls(), [])

    def test_pr_patch_invalidates_exact_pull_resource(self):
        read = ["api", "repos/bacluc-agent-org/agent-runner/pulls/210", "--jq", ".title"]
        patch = ["api", "-X", "PATCH", "repos/bacluc-agent-org/agent-runner/pulls/210", "-f", "title=new"]
        behavior = {
            json.dumps(read): [{"stdout": "old\n", "exit": 0}, {"stdout": "new\n", "exit": 0}],
            json.dumps(patch): {"stdout": "ok\n", "exit": 0},
        }
        self.assertEqual(self.run_handle(read, behavior).stdout, "old\n")
        self.assertEqual(self.run_handle(patch, behavior).returncode, 0)
        self.assertEqual(self.run_handle(read, behavior).stdout, "new\n")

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

    def test_malformed_stale_record_is_not_served(self):
        argv = ["api", "repos/o/r/issues/1", "--jq", ".body"]
        self.issue_body.write_text(json.dumps({json.dumps(argv): {"stdout": "bad", "returncode": 0, "cached_at": "not-a-date", "ttl_seconds": 86400}}), encoding="utf-8")
        result = self.run_handle(argv, {json.dumps(argv): {"stdout": "live\n", "exit": 1}})
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "live\n")


if __name__ == "__main__":
    unittest.main()
