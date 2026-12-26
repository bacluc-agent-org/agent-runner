import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
STANDING_ISSUE = "https://github.com/bacluc-agent/agent-todo/issues/600"
STANDING_REPO = "bacluc-agent/agent-todo"
STANDING_MARKER = "Never close this issue"
STANDING_BODIES = json.dumps({f"repos/{STANDING_REPO}#600": STANDING_MARKER})
DENIAL_GUIDANCE = "use a plain absolute URL without a closing keyword (Fixes/Closes/Resolves)."
FAKE = '''#!/usr/bin/env python3
import json, os, re, sys
from pathlib import Path
if sys.argv[1:] == ["alias", "list"]:
    print(os.environ.get("TEST_ALIASES", ""), end="")
    sys.exit(int(os.environ.get("TEST_ALIAS_STATUS", "0")))
with Path(os.environ["TEST_LOG"]).open("a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
if (len(sys.argv[1:]) == 4 and sys.argv[1] == "api"
        and re.fullmatch(r"repos/[^/]+/[^/]+/issues/[0-9]+", sys.argv[2])
        and sys.argv[3:5] == ["--jq", ".body"]):
    if os.environ.get("TEST_ISSUE_FETCH_FAIL"):
        print("issue fetch failed", file=sys.stderr)
        sys.exit(int(os.environ["TEST_ISSUE_FETCH_FAIL"]))
    repo, number = sys.argv[2].split("/issues/")
    body = json.loads(os.environ.get("TEST_ISSUE_BODIES", "{}")).get(repo + "#" + number, "")
    print("" if body is None else body)
    sys.exit(0)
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


class WrapperTestCase(unittest.TestCase):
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

    def log_calls(self):
        log = Path(self.env["TEST_LOG"])
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def call(self, argv, allowed=True, logged=None, warning=None, stdin="payload\n", **env):
        log = Path(self.env["TEST_LOG"])
        log.unlink(missing_ok=True)
        result = subprocess.run(["bash", "-c", 'exec gh "$@"', "test", *argv],
                                cwd="/tmp", env=dict(self.env, **env), input=stdin,
                                capture_output=True, text=True)
        calls = self.log_calls()
        if logged is not None:
            self.assertEqual(calls, logged)
        if allowed:
            self.assertEqual(result.returncode, int(env.get("TEST_STATUS", "0")), result.stderr)
            self.assertEqual(json.loads(result.stdout), {"argv": argv, "stdin": stdin})
            if warning:
                self.assertIn(warning, result.stderr)
            else:
                self.assertEqual(result.stderr, "backend stderr\n")
            if logged is None:
                self.assertEqual(calls, [argv])
        else:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("gh cli wrapper:", result.stderr)
            if logged is None:
                self.assertFalse(log.exists(), result.stdout)
        return result


class CliWrapperTest(WrapperTestCase):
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

    def test_api(self):
        for endpoint in ("repos/ecamp/ecamp3/pulls", "/repos/ecamp/ecamp3/pulls", "https://api.github.com/repos/ecamp/ecamp3/pulls"):
            for flags in (["-X", "POST"], ["--method=POST"], ["-XPOST"], ["-f", "title=test"], ["-Ftitle=test"], ["--input", "-"]):
                self.call(["api", endpoint, *flags], False)
                self.call(["api", endpoint.replace("ecamp/ecamp3", "BaClUc-AgEnT/r"), *flags],
                          warning="could not parse PR request body" if "--input" in flags else None)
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


class StandingIssueGuardTest(WrapperTestCase):
    def fetch(self, repo=STANDING_REPO, number=600):
        return ["api", f"repos/{repo}/issues/{number}", "--jq", ".body"]

    def write_file(self, name, text):
        path = self.directory / name
        path.write_text(text)
        return str(path)

    def assert_standing_denial(self, argv, logged, stdin="payload\n", **env):
        result = self.call(argv, False, logged=logged, stdin=stdin,
                           TEST_ISSUE_BODIES=STANDING_BODIES, **env)
        self.assertIn(STANDING_ISSUE, result.stderr)
        self.assertIn(DENIAL_GUIDANCE, result.stderr)
        return result

    def test_create_denies_standing_closing_links(self):
        fetch = self.fetch()
        for body in ("Fixes #600", f"Closes {STANDING_ISSUE}", f"Resolves {STANDING_REPO}#600"):
            self.assert_standing_denial(["pr", "create", "-R", STANDING_REPO, "--body", body], [fetch])
        self.assert_standing_denial(
            ["pr", "create", "-R", STANDING_REPO, "--body", "Fixes, closes: #600 and #600"], [fetch])

    def test_new_and_edit_deny_standing_closing_links(self):
        fetch = self.fetch()
        self.assert_standing_denial(["pr", "new", "-R", STANDING_REPO, "--body", "Fixes #600"], [fetch])
        self.assert_standing_denial(
            ["pr", "edit", "123", "-R", STANDING_REPO, "--body", "Fixes #600"], [fetch])
        self.assert_standing_denial(
            ["pr", "edit", f"https://github.com/{STANDING_REPO}/pull/1", "--body", "Fixes #600"], [fetch])

    def test_repo_flag_before_subcommand_reaches_guard(self):
        fetch = self.fetch()
        for flags in (["-R", STANDING_REPO], [f"-R{STANDING_REPO}"], [f"-R={STANDING_REPO}"],
                      ["--repo", STANDING_REPO], [f"--repo={STANDING_REPO}"]):
            self.assert_standing_denial(["pr", *flags, "create", "--body", "Fixes #600"], [fetch])
        self.assert_standing_denial(
            ["pr", "-R", STANDING_REPO, "edit", "123", "--body", "Fixes #600"], [fetch])

    def test_body_file_sources_deny_standing(self):
        fetch = self.fetch()
        path = self.write_file("body.md", "Fixes #600")
        self.assert_standing_denial(["pr", "create", "-R", STANDING_REPO, "-F", "-"], [fetch],
                                    stdin="Fixes #600\n")
        self.assert_standing_denial(["pr", "create", "-R", STANDING_REPO, "--body-file", "-"], [fetch],
                                    stdin="Fixes #600\n")
        self.assert_standing_denial(["pr", "create", "-R", STANDING_REPO, "-F", "@-"], [fetch],
                                    stdin="Fixes #600\n")
        self.assert_standing_denial(
            ["pr", "create", "-R", STANDING_REPO, "--body-file", f"@{path}"], [fetch])
        self.assert_standing_denial(["pr", "create", "-R", STANDING_REPO, "--body-file", path], [fetch])
        self.assert_standing_denial(
            ["pr", "create", "-R", STANDING_REPO, "-F", "Fixes #600"], [fetch])

    def test_api_pull_body_sources_deny_standing(self):
        fetch = self.fetch()
        json_path = self.write_file("body.json", json.dumps({"body": "Fixes #600"}))
        marker_path = self.write_file("marker.md", "Fixes #600")
        payload = json.dumps({"body": "Fixes #600"})
        for endpoint, method in ((f"repos/{STANDING_REPO}/pulls", []),
                                 (f"repos/{STANDING_REPO}/pulls/1", ["-XPATCH"])):
            base = ["api", endpoint, *method]
            self.assert_standing_denial([*base, "-f", "body=Fixes #600"], [fetch])
            self.assert_standing_denial([*base, "-F", "body=@-"], [fetch], stdin="Fixes #600\n")
            self.assert_standing_denial([*base, "-F", f"body=@{marker_path}"], [fetch])
            self.assert_standing_denial([*base, "--input", f"@{json_path}"], [fetch])
            self.assert_standing_denial([*base, "--input", "@-"], [fetch], stdin=payload)
            self.assert_standing_denial([*base, "--input", json_path], [fetch])
            self.assert_standing_denial([*base, "--input", "-"], [fetch], stdin=payload)
            self.assert_standing_denial([*base, "--input", payload], [fetch])

    def test_plain_absolute_url_is_allowed_without_fetch(self):
        argv = ["pr", "create", "-R", STANDING_REPO, "--body", STANDING_ISSUE]
        self.call(argv, logged=[argv], TEST_ISSUE_BODIES=STANDING_BODIES)
        argv = ["pr", "create", "-R", STANDING_REPO, "--body-file", "-"]
        self.call(argv, logged=[argv], stdin=STANDING_ISSUE, TEST_ISSUE_BODIES=STANDING_BODIES)
        argv = ["api", f"repos/{STANDING_REPO}/pulls", "-f", f"body={STANDING_ISSUE}"]
        self.call(argv, logged=[argv], TEST_ISSUE_BODIES=STANDING_BODIES)

    def test_closing_link_to_ordinary_issue_is_allowed_and_forwarded(self):
        fetch = self.fetch(number=601)
        argv = ["pr", "create", "-R", STANDING_REPO, "--body", "Fixes #601"]
        self.call(argv, logged=[fetch, argv], TEST_ISSUE_BODIES=STANDING_BODIES)
        argv = ["api", f"repos/{STANDING_REPO}/pulls", "-f", "body=Fixes #601"]
        self.call(argv, logged=[fetch, argv], TEST_ISSUE_BODIES=STANDING_BODIES)

    def test_fetch_failure_allows_with_warning(self):
        argv = ["pr", "create", "-R", STANDING_REPO, "--body", "Fixes #600"]
        result = self.call(argv, logged=[self.fetch(), argv],
                           warning=f"could not fetch {STANDING_REPO}#600",
                           TEST_ISSUE_FETCH_FAIL="1", TEST_ISSUE_BODIES=STANDING_BODIES)
        self.assertIn("issue fetch failed", result.stderr)

    def test_unreadable_body_source_allows_with_warning(self):
        missing = str(self.directory / "missing")
        for argv in (
            ["pr", "create", "-R", STANDING_REPO, "--body-file", f"@{missing}"],
            ["api", f"repos/{STANDING_REPO}/pulls", "-F", f"body=@{missing}"],
            ["api", f"repos/{STANDING_REPO}/pulls", "--input", f"@{missing}"],
        ):
            self.call(argv, logged=[argv], warning="could not read body source")

    def test_issue_patch_is_not_guarded(self):
        argv = ["api", f"repos/{STANDING_REPO}/issues/600", "-XPATCH", "-f", "body=Fixes #600"]
        self.call(argv, logged=[argv], TEST_ISSUE_BODIES=STANDING_BODIES)

    def test_raw_field_and_body_flag_stay_literal(self):
        marker = self.write_file("literal.md", f"Fixes #600\n{STANDING_MARKER}")
        argv = ["api", f"repos/{STANDING_REPO}/pulls", "-f", f"body=@{marker}"]
        self.call(argv, logged=[argv], TEST_ISSUE_BODIES=STANDING_BODIES)
        argv = ["pr", "create", "-R", STANDING_REPO, "--body", f"@{marker}"]
        self.call(argv, logged=[argv], TEST_ISSUE_BODIES=STANDING_BODIES)

    def test_field_bare_path_stays_literal(self):
        path = self.write_file("bare.md", "Fixes #600")
        argv = ["api", f"repos/{STANDING_REPO}/pulls", "-F", f"body={path}"]
        self.call(argv, logged=[argv], TEST_ISSUE_BODIES=STANDING_BODIES)

    def test_invalid_input_json_is_allowed_and_stdin_forwarded(self):
        for flags in (["--input", "-"], ["--input", "@-"]):
            argv = ["api", f"repos/{STANDING_REPO}/pulls", *flags]
            self.call(argv, logged=[argv], stdin="not json",
                      warning="could not parse PR request body")

    def test_unrelated_qualified_issue_is_ignored(self):
        body = "Fixes bacluc-agent/other#600 and https://github.com/bacluc-agent/other/issues/600"
        argv = ["pr", "create", "-R", STANDING_REPO, "--body", body]
        self.call(argv, logged=[argv], TEST_ISSUE_BODIES=STANDING_BODIES)

    def test_unreadable_input_path_warns_and_forwards(self):
        missing = str(self.directory / "missing.json")
        argv = ["api", f"repos/{STANDING_REPO}/pulls", "--input", missing]
        self.call(argv, logged=[argv], warning="could not read body source")

    def test_bare_number_without_repo_denied_on_edit(self):
        result = self.call(["pr", "edit", "123", "--body", "Fixes #600"], False, logged=[])
        self.assertIn("no repository is known", result.stderr)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--prepare-backend":
        print(prepare_backend(Path(sys.argv[2])).parent)
    elif sys.argv[1:] == ["--verify-installed"]:
        verify_installed()
    else:
        unittest.main()
