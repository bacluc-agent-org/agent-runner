import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
FAKE = '''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
if sys.argv[1:] == ["alias", "list"]:
    print(os.environ.get("TEST_ALIASES", ""), end="")
    sys.exit(int(os.environ.get("TEST_ALIAS_STATUS", "0")))
if (len(sys.argv) >= 4 and sys.argv[1] == "api"
        and sys.argv[2].lower() == os.environ.get("TEST_ISSUE_ENDPOINT", "").lower()
        and sys.argv[3] == "--jq"):
    with Path(os.environ["TEST_LOG"]).open("a") as log:
        log.write(json.dumps(["issue-lookup", sys.argv[2]]) + "\\n")
    print(os.environ.get("TEST_ISSUE_BODY", ""), end="")
    sys.exit(int(os.environ.get("TEST_ISSUE_STATUS", "0")))
if sys.argv[1:] == ["repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"]:
    print(os.environ.get("TEST_CURRENT_REPO", ""), end="")
    sys.exit(int(os.environ.get("TEST_CURRENT_REPO_STATUS", "0")))
with Path(os.environ["TEST_LOG"]).open("a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
print(json.dumps({"argv": sys.argv[1:], "stdin": sys.stdin.read()}))
print("backend stderr", file=sys.stderr)
sys.exit(int(os.environ.get("TEST_STATUS", "0")))
'''


def prepare_backend(directory):
    backend = directory / "bin" / "gh"
    backend.parent.mkdir(parents=True, exist_ok=True)
    backend.write_text(FAKE)
    backend.chmod(0o755)
    return backend


def verify_installed():
    with tempfile.TemporaryDirectory() as directory:
        env = dict(os.environ, TEST_LOG=str(Path(directory) / "log"), TEST_STATUS="23")
        log = Path(env["TEST_LOG"])
        for repo in ("BaClUc-AgEnT/ecamp3", "bacluc-agent-org/r"):
            argv = ["pr", "create", "-R", repo, "--body-file", "-"]
            result = subprocess.run(["bash", "-c", 'exec gh "$@"', "test", *argv],
                                    cwd=directory, env=env, input="body from stdin",
                                    capture_output=True, text=True)
            assert result.returncode == 23, result.stderr
            assert json.loads(result.stdout) == {"argv": argv, "stdin": "body from stdin"}
            assert result.stderr == "backend stderr\n"
            log.unlink()
        result = subprocess.run(["bash", "-c", 'gh pr create -R ecamp/ecamp3 --base devel --head bacluc-agent:issue-221-move-doctrine-validate-to-required-ci'],
                                cwd=directory, env=env, capture_output=True, text=True)
        assert result.returncode != 0
        assert "gh cli wrapper:" in result.stderr
        assert not log.exists()
        for denied in ("gh pr create -R ecamp/ecamp3 --repo ecamp/ecamp3",
                       "gh pr create -R bacluc-agent-orgevil/r",
                       "gh pr create --repo ecamp/ecamp3 --base devel --head bacluc-agent:issue-221-move-doctrine-validate-to-required-ci"):
            result = subprocess.run(["bash", "-c", denied], cwd=directory, env=env,
                                    capture_output=True, text=True)
            assert result.returncode != 0, denied
            assert "gh cli wrapper:" in result.stderr, denied
            assert not log.exists(), denied
    print("Installed composite wrapper: forwarding and historical denial passed")


class CliWrapperTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.backend = prepare_backend(self.directory)
        self.env = dict(os.environ, RUNNER_TEMP=str(self.directory),
                        GITHUB_PATH=str(self.directory / "path"),
                        PATH=f"{self.backend.parent}:{os.environ['PATH']}",
                        TEST_LOG=str(self.directory / "log"), GH_HOST="github.com")
        result = subprocess.run(["bash", str(ROOT / "scripts/install-gh-cli-wrapper.sh")],
                                env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.env["PATH"] = f"{(self.directory / 'path').read_text().strip()}:{self.env['PATH']}"

    def call(self, argv, allowed=True, **env):
        log = Path(self.env["TEST_LOG"])
        log.unlink(missing_ok=True)
        payload = env.pop("STDIN", "payload\n")
        if "--input" in argv and "-" in argv and "pulls" in " ".join(argv):
            payload = env.pop("STDIN", '{"body": "payload"}')
        result = subprocess.run(["bash", "-c", 'exec gh "$@"', "test", *argv],
                                cwd="/tmp", env=dict(self.env, **env), input=payload,
                                capture_output=True, text=True)
        if allowed:
            self.assertEqual(result.returncode, int(env.get("TEST_STATUS", "0")), result.stderr)
            self.assertEqual(json.loads(result.stdout), {"argv": argv, "stdin": payload})
            self.assertEqual(result.stderr, "backend stderr\n")
            calls = [line for line in log.read_text().splitlines()
                     if '"issue-lookup"' not in line and '"--jq", ".body"' not in line]
            self.assertEqual(calls, [json.dumps(argv)])
        else:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("gh cli wrapper:", result.stderr)
            calls = [line for line in log.read_text().splitlines()
                     if '"issue-lookup"' not in line] if log.exists() else []
            self.assertFalse(calls, result.stdout)

    def test_creation(self):
        self.call(["pr", "create", "-R", "ecamp/ecamp3", "--base", "devel", "--head",
                   "bacluc-agent:issue-221-move-doctrine-validate-to-required-ci"], False)
        self.call(["pr", "create", "-R", "bacluc-agent-org/r"])
        for command in ("create", "new"):
            for repo in ("BacLuc/r", "BaClUc-AgEnT/r", "github.com/BacLuc/r", "https://github.com/BacLuc/r"):
                for flags in (["-R", repo], ["-R" + repo], ["-R=" + repo], ["--repo", repo], ["--repo=" + repo]):
                    self.call(["pr", command, *flags, "--title", "--repo=outsider/r", "--body", "-Rbad/r"])
            for flags in ([], ["-R", "outsider/r"], ["-R", "BacLuc-evil/r"],
                          ["-R", "evil.com/BacLuc/r"], ["-R", "BacLuc/r", "--repo", "BacLuc/r"],
                          ["-R", "ecamp/ecamp3", "--repo", "ecamp/ecamp3"], ["--repo", "ecamp/ecamp3"],
                          ["--body", "--repo=BacLuc/r"], ["--title=-RBacLuc/r"],
                          ["-R", "BacLuc/r", "--unknown"], ["-R"], ["--", "-R", "BacLuc/r"]):
                self.call(["pr", command, *flags], False)
        self.call(["pr", "-RBacLuc/r", "create", "--body=-Rbad/r"])
        self.call(["pr", "create", "-RBacLuc/r"], False, GH_HOST="evil.com")

    def test_standing_issue_body_guard(self):
        self.env.update(TEST_ISSUE_ENDPOINT="repos/BacLuc/r/issues/600",
                        TEST_ISSUE_BODY="Never close this issue")
        body_file = self.directory / "body.txt"
        body_file.write_text("Fixes #600")
        body_at_file = self.directory / "body-at-file.txt"
        body_at_file.write_text("Fixes #600")
        json_file = self.directory / "body.json"
        json_file.write_text('{"body": "Fixes #600"}')
        for argv in (
            ["pr", "create", "-R", "BacLuc/r", "-F", str(body_file)],
            ["pr", "create", "-R", "BacLuc/r", "--body", "@%s" % body_at_file],
            ["pr", "new", "-R", "BacLuc/r", "--body-file", "-"],
            ["pr", "edit", "12", "-R", "BacLuc/r", "--body", "@-"],
            ["api", "repos/BacLuc/r/pulls", "-XPOST", "-f", "body=Fixes #600"],
            ["api", "repos/BacLuc/r/pulls", "-XPOST", "-F", "body=@%s" % body_at_file],
            ["api", "repos/BacLuc/r/pulls", "-XPOST", "-f", "body=@-"],
            ["api", "repos/BacLuc/r/pulls", "-XPOST", "-F", "body=@-"],
            ["api", "repos/BacLuc/r/pulls/12", "-XPATCH", "--input", str(json_file)],
        ):
            with self.subTest(argv=argv):
                self.call(argv, False, STDIN="Fixes #600")
        self.call(["api", "repos/BacLuc/r/pulls/12", "-XPATCH", "--input=-"], False,
                  STDIN='{"body": "Fixes #600"}')
        self.env["TEST_ISSUE_ENDPOINT"] = "repos/BacLuc/r/issues/601"
        self.env["TEST_ISSUE_BODY"] = "ordinary issue"
        self.call(["pr", "create", "-R", "BacLuc/r", "--body", "Fixes #601"])
        self.call(["pr", "create", "-R", "BacLuc/r",
                   "--body", "Please see https://github.com/BacLuc/r/issues/600"])
        self.env["TEST_ISSUE_STATUS"] = "1"
        self.call(["pr", "create", "-R", "BacLuc/r", "--body", "Fixes #600"])

    def test_unrelated_repository_reference_is_allowed(self):
        self.env.update(TEST_ISSUE_ENDPOINT="repos/BacLuc/r/issues/600",
                        TEST_ISSUE_BODY="Never close this issue")
        self.call(["pr", "create", "-R", "BacLuc/r",
                   "--body", "Fixes other/r#600"])
        self.call(["api", "repos/BacLuc/r/pulls", "-XPOST",
                   "--raw-field", "body=Fixes other/r#600"])

    def test_all_rest_body_field_aliases_guard_body(self):
        self.env.update(TEST_ISSUE_ENDPOINT="repos/BacLuc/r/issues/600",
                        TEST_ISSUE_BODY="Never close this issue")
        for option in ("-f", "--raw-field", "-F", "--field"):
            with self.subTest(option=option):
                self.call(["api", "repos/BacLuc/r/pulls", "-XPOST",
                           option, "body=Fixes #600"], False)

    def test_rest_input_at_path_guards_body(self):
        self.env.update(TEST_ISSUE_ENDPOINT="repos/BacLuc/r/issues/600",
                        TEST_ISSUE_BODY="Never close this issue")
        json_file = self.directory / "body-at-path.json"
        json_file.write_text('{"body": "Fixes #600"}')
        self.call(["api", "repos/BacLuc/r/pulls/12", "-XPATCH",
                   "--input", "@%s" % json_file], False)

    def test_body_sources_fail_open_and_preserve_stdin(self):
        self.env.update(TEST_ISSUE_ENDPOINT="repos/BacLuc/r/issues/600",
                        TEST_ISSUE_BODY="Never close this issue")
        unreadable = self.directory / "missing.txt"
        result = subprocess.run(
            ["bash", "-c", 'exec gh "$@"', "test", "pr", "create", "-R", "BacLuc/r",
             "--body-file", str(unreadable)],
            cwd="/tmp", env=self.env, input="unchanged\n", capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["stdin"], "unchanged\n")
        self.assertIn("could not inspect body source", result.stderr)

        malformed = self.directory / "malformed.json"
        malformed.write_text("{")
        result = subprocess.run(
            ["bash", "-c", 'exec gh "$@"', "test", "api", "repos/BacLuc/r/pulls/12",
             "-XPATCH", "--input", str(malformed)],
            cwd="/tmp", env=self.env, input="unchanged\n", capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["stdin"], "unchanged\n")
        self.assertIn("could not inspect API body source", result.stderr)

    def test_body_guard_caches_lookup_and_consumes_stdin_once(self):
        self.env.update(TEST_ISSUE_ENDPOINT="repos/BacLuc/r/issues/600",
                        TEST_ISSUE_BODY="ordinary issue")
        result = subprocess.run(
            ["bash", "-c", 'exec gh "$@"', "test", "pr", "create", "-R", "BacLuc/r",
             "--body", "ordinary", "--body-file", "-"],
            cwd="/tmp", env=self.env, input="Fixes #600\n",
            capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["stdin"], "Fixes #600\n")
        self.assertEqual(
            sum('"issue-lookup", "repos/bacluc/r/issues/600"' in line
                for line in Path(self.env["TEST_LOG"]).read_text().splitlines()),
            1,
        )
        self.assertEqual(Path(self.env["TEST_LOG"]).read_text().count('"--body-file", "-"'), 1)

        self.call(["api", "repos/BacLuc/r/issues/12", "-XPATCH", "-f", "body=Fixes #600"])
        self.env["TEST_ISSUE_BODY"] = "Never close this issue"
        self.call(["api", "repos/BacLuc/r/pulls/12", "-XPATCH", "--input", "@-"], False,
                  STDIN='{"body": "Fixes #600"}')
        self.env["TEST_CURRENT_REPO"] = "BacLuc/r"
        self.call(["pr", "edit", "12", "--body", "Fixes #600"], False)

    def test_api(self):
        for endpoint in ("repos/ecamp/ecamp3/pulls", "/repos/ecamp/ecamp3/pulls", "https://api.github.com/repos/ecamp/ecamp3/pulls"):
            for flags in (["-X", "POST"], ["--method=POST"], ["-XPOST"], ["-f", "title=test"], ["-Ftitle=test"], ["--input", "-"]):
                self.call(["api", endpoint, *flags], False)
                self.call(["api", endpoint.replace("ecamp/ecamp3", "BaClUc-AgEnT/r"), *flags])
            self.call(["api", endpoint])
            self.call(["api", endpoint, "-XGET", "-f", "q=hello"])
        for endpoint in ("graphql", "/graphql", "https://api.github.com/graphql", "repos/{owner}/{repo}/pulls",
                         "repos/ecamp/ecamp3/pulls/", "repos/BacLuc/r/../r/pulls", "repos/BacLuc/r/%70ulls",
                         "repos/BacLuc/r//pulls", "repos/BacLuc/r/pulls?x=1", "https://evil.com/repos/BacLuc/r/pulls",
                         "https://api.github.com//repos/BacLuc/r/pulls", "repositories/123/pulls",
                         "api/v3/repos/BacLuc/r/pulls"):
            self.call(["api", endpoint, "--input=-"], False)
        for flags in (["--hostname", "evil.com"], ["--hostname=github.com", "--hostname=github.com"],
                      ["-XPOST", "-XGET"], ["-HHost:evil.com"], ["-HX-HTTP-Method-Override:POST"],
                      ["--unknown"], ["repos/BacLuc/r/pulls"]):
            self.call(["api", "repos/ecamp/ecamp3/pulls", *flags], False)
        self.call(["api", "repos/BacLuc/r/pulls/", "-X", "POST", "-f", "title=test"])
        self.call(["api", "repos/BacLuc/r/contents/", "--jq", ".[].name"])
        self.call(["api", "graphql", "-XGET"], False)
        self.call(["api", "graphql", "-f", "query=query { organization(login: owner) { projectV2(number: number) { id } } }"])
        self.call(["api", "graphql", "-f", "query=mutation { updateProjectV2ItemPosition(input: {projectId: id, itemId: id, afterId: null}) { projectV2Item { id } } }"])
        self.call(["api", "graphql", "-f", "query=query { repository(owner: owner, name: name) { id } }"] , False)
        self.call(["api", "repos/BacLuc/r/pulls", "-f", "body=--hostname=evil.com", "--hostname=github.com"])

    def test_revert(self):
        for argv in (
            ["pr", "revert", "123", "-R", "ecamp/ecamp3", "--title", "Revert change", "--body", "Revert change"],
            ["pr", "-R", "ecamp/ecamp3", "revert", "123"],
            ["pr", "--repo=ecamp/ecamp3", "revert", "123"],
            ["pr", "revert", "https://github.com/ecamp/ecamp3/pull/123"],
            ["pr", "revert", "123"],
            ["pr", "revert", "123", "-R", "BacLuc/r", "-R", "ecamp/ecamp3"],
            ["pr", "revert", "-R", "BacLuc/r"],
            ["pr", "revert", "--help"],
            ["pr", "revert", "123", "-R", "BacLuc/r", "--unknown"],
            ["api", "repos/ecamp/ecamp3/pulls/123/reverts", "-XPOST"],
            ["api", "repos/ecamp/ecamp3/pulls/123/reverts", "-f", "title=test"],
        ):
            self.call(argv, False)
        for argv in (
            ["pr", "revert", "123", "-R", "BaClUc-AgEnT/r", "--title", "Revert change", "--body", "Revert change"],
            ["pr", "revert", "https://github.com/BacLuc/r/pull/123"],
            ["pr", "-R", "BacLuc/r", "revert", "123"],
            ["api", "repos/BacLuc/r/pulls/123/reverts", "-XPOST"],
            ["api", "repos/ecamp/ecamp3/pulls/123/reverts", "-XGET"],
        ):
            self.call(argv)

    def test_merge(self):
        for argv in (
            ["pr", "merge", "123"],
            ["pr", "merge", "123", "-R", "ecamp/ecamp3"],
            ["pr", "merge", "https://github.com/ecamp/ecamp3/pull/123"],
            ["pr", "merge", "123", "-R", "BacLuc/r", "-R", "BacLuc/r"],
            ["pr", "merge", "123", "-R", "ecamp/ecamp3", "--unknown"],
        ):
            self.call(argv, False)
        for argv in (
            ["pr", "merge", "123", "-R", "BacLuc/r", "--admin"],
            ["pr", "merge", "https://github.com/bacluc-agent/r/pull/123", "--auto"],
        ):
            self.call(argv)

    def test_other_calls_and_aliases(self):
        for argv in (["issue", "comment", "234", "-R", "outsider/r", "--body", "pr create"],
                     ["pr", "view", "10800", "-R", "ecamp/ecamp3"], ["search", "issues", "test"],
                     ["repo", "fork", "ecamp/ecamp3", "--org", "bacluc-agent"],
                     ["workflow", "run", "ci.yml", "--ref", "issue-234"],
                      ["api", "repos/BacLuc/r/issues/1/comments", "-fbody=test"],
                      ["api", "repos/BacLuc/r/issues/comments/1", "-XPATCH", "-fbody=test"],
                      ["api", "repos/ecamp/ecamp3/forks", "-XPOST"],
                     ["api", "search/issues", "-XGET", "-fq=repo:ecamp/ecamp3"],
                     ["api", "repos/ecamp/ecamp3/actions/workflows/ci.yml/dispatches", "-fref=main"]):
            self.call(argv, TEST_STATUS="17")
        for argv in (
            ["api", "repos/ecamp/ecamp3/issues/1/comments", "-XPOST", "-fbody=test"],
            ["api", "repos/ecamp/ecamp3/git/refs", "-XPOST", "-fref=refs/heads/x"],
            ["api", "user/repos", "-XPOST", "-fname=test"],
        ):
            self.call(argv, False)
        for argv in (["alias", "set", "p", "pr create"], ["extension", "exec", "p"], ["extensions", "exec", "p"],
                     ["custom"], ["--repo=BacLuc/r", "pr", "create"]):
            self.call(argv, False)
        self.call(["pr", "view"], False, TEST_ALIASES="pr: !echo bypass\n")
        self.call(["pr", "view"], False, TEST_ALIAS_STATUS="1")
        self.call(["pr", "view"], TEST_ALIASES="co: pr checkout\n")

    def test_subsequent_step_probe(self):
        result = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--verify-installed"],
                                env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_installer_recursion_and_missing_backend(self):
        result = subprocess.run(["bash", str(ROOT / "scripts/install-gh-cli-wrapper.sh")],
                                env=self.env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("gh cli wrapper:", result.stderr)
        self.backend.unlink()
        self.call(["pr", "view"], False)
        empty = self.directory / "empty"
        empty.mkdir()
        result = subprocess.run(["/bin/bash", str(ROOT / "scripts/install-gh-cli-wrapper.sh")],
                                env=dict(self.env, PATH=str(empty)), capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("gh cli wrapper:", result.stderr)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--prepare-backend":
        print(prepare_backend(Path(sys.argv[2])).parent)
    elif sys.argv[1:] == ["--verify-installed"]:
        verify_installed()
    else:
        unittest.main()
