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
        env.pop("ISSUE_REPOSITORY", None)
        env.pop("GH_CACHE_ISSUE", None)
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
        argv = ["pr", "create", "-R", "BacLuc/provision-machines", "--base", "devel"]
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
                       "gh pr create --repo ecamp/ecamp3 --base devel --head bacluc-agent:issue-221-move-doctrine-validate-to-required-ci",
                       "gh pr create -R BacLuc/provision-machines --base main",
                       "gh pr create -R https://github.com/BacLuc/provision-machines.git --base main",
                       "gh pr create -R BacLuc/provision-machines"):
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
        self.env.pop("ISSUE_REPOSITORY", None)
        self.env.pop("GH_CACHE_ISSUE", None)
        result = subprocess.run(["bash", str(ROOT / "scripts/install-gh-cli-wrapper.sh")],
                                env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.env["PATH"] = f"{(self.directory / 'path').read_text().strip()}:{self.env['PATH']}"

    def call(self, argv, allowed=True, **env):
        log = Path(self.env["TEST_LOG"])
        log.unlink(missing_ok=True)
        with tempfile.TemporaryDirectory() as cache_dir:
            call_env = dict(self.env, **env)
            call_env["RUNNER_TEMP"] = cache_dir
            result = subprocess.run(["bash", "-c", 'exec gh "$@"', "test", *argv],
                                    cwd="/tmp", env=call_env, input="payload\n",
                                    capture_output=True, text=True)
        if allowed:
            self.assertEqual(result.returncode, int(env.get("TEST_STATUS", "0")), result.stderr)
            self.assertEqual(json.loads(result.stdout), {"argv": argv, "stdin": "payload\n"})
            self.assertEqual(result.stderr, "backend stderr\n")
            self.assertEqual(log.read_text().splitlines(), [json.dumps(argv)])
        else:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("gh cli wrapper:", result.stderr)
            self.assertFalse(log.exists(), result.stdout)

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

    def test_provision_machines_pr_requires_devel_base(self):
        for argv in (
            ["pr", "create", "-R", "BacLuc/provision-machines", "--base", "devel"],
            ["pr", "new", "--repo=bacluc/provision-machines", "--base=devel"],
            ["pr", "create", "-R", "https://github.com/BacLuc/provision-machines", "-B", "devel"],
            ["pr", "create", "-R", "https://github.com/BacLuc/provision-machines.git", "--base", "devel"],
            ["pr", "create", "-R", "BacLuc/provision-machines.git", "-B", "devel"],
            ["pr", "create", "-R", "github.com/BacLuc/provision-machines.GIT", "--base=devel"],
            ["pr", "create", "-R", "BacLuc/provision-machines", "-Bdevel"],
            ["pr", "-R", "BacLuc/provision-machines", "create", "--base", "devel"],
            ["pr", "create", "-R", "bacluc-agent/provision-machines", "--base", "main"],
            ["pr", "create", "-R", "BacLuc/provision-machines-evil", "--base", "main"],
            ["pr", "create", "-R", "BacLuc/r", "--base", "main"],
        ):
            self.call(argv)

        for argv in (
            ["pr", "create", "-R", "BacLuc/provision-machines"],
            ["pr", "create", "-R", "BacLuc/provision-machines", "--base", "main"],
            ["pr", "create", "-R", "BacLuc/provision-machines", "--base", "master"],
            ["pr", "create", "-R", "BacLuc/provision-machines", "--base="],
            ["pr", "create", "-R", "BacLuc/provision-machines", "--base", "devel", "--base", "main"],
            ["pr", "create", "-R", "BACLUC/PROVISION-MACHINES", "-B", "main"],
            ["pr", "create", "-R", "https://github.com/BacLuc/provision-machines.git"],
            ["pr", "create", "-R", "https://github.com/bacluc/provision-machines.git", "--base", "main"],
            ["pr", "create", "-R", "BacLuc/provision-machines.GIT", "--base", "main"],
            ["pr", "-R", "BacLuc/provision-machines", "create", "--base", "main"],
        ):
            self.call(argv, False)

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

    def test_installed_wrapper_uses_typescript_cache_runtime(self):
        argv = ["api", "repos/bacluc-agent/agent-todo/issues/579", "--jq", ".body"]
        log = Path(self.env["TEST_LOG"])
        log.unlink(missing_ok=True)
        first = subprocess.run(["bash", "-c", 'exec gh "$@"', "test", *argv],
                               cwd="/tmp", env=self.env, capture_output=True, text=True)
        second = subprocess.run(["bash", "-c", 'exec gh "$@"', "test", *argv],
                                cwd="/tmp", env=self.env, capture_output=True, text=True)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(second.stdout, first.stdout)
        self.assertEqual(json.loads(second.stdout)["argv"], argv)
        self.assertEqual([json.loads(line) for line in log.read_text().splitlines()], [argv])
        self.assertTrue((self.directory / "gh-cli-cache" / "snapshot.json").exists())

    def test_authorization_headers_bypass_cache_and_forward_to_backend(self):
        log = Path(self.env["TEST_LOG"])
        log.unlink(missing_ok=True)
        initial = ["api", "repos/o/r/issues/1", "--jq", ".body"]
        first = subprocess.run(["bash", "-c", 'exec gh "$@"', "test", *initial],
                               cwd="/tmp", env=self.env, input="payload\n",
                               capture_output=True, text=True)
        self.assertEqual(first.returncode, 0, first.stderr)
        snapshot = self.directory / "gh-cli-cache" / "snapshot.json"
        before = json.loads(snapshot.read_text())
        requests = [
            ["-H", "Authorization: Bearer test-token-one"],
            ["--header", "aUtHoRiZaTiOn: Bearer test-token-two"],
            ["-HAuthorization: Bearer test-token-four"],
            ["--header=Authorization: Bearer test-token-five"],
        ]
        calls = []
        for header in requests:
            argv = ["api", "repos/o/r/issues/1", *header]
            calls.append(argv)
            result = subprocess.run(["bash", "-c", 'exec gh "$@"', "test", *argv],
                                    cwd="/tmp", env=self.env, input="payload\n",
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["argv"], argv)

        self.assertEqual([json.loads(line) for line in log.read_text().splitlines()], [initial, *calls])
        self.assertEqual(json.loads(snapshot.read_text()), before)

    def test_add_header_authentication_is_forwarded_without_cache_write(self):
        log = Path(self.env["TEST_LOG"])
        log.unlink(missing_ok=True)
        initial = ["api", "repos/o/r/issues/1", "--jq", ".body"]
        first = subprocess.run(["bash", "-c", 'exec gh "$@"', "test", *initial],
                               cwd="/tmp", env=self.env, input="payload\n",
                               capture_output=True, text=True)
        self.assertEqual(first.returncode, 0, first.stderr)
        snapshot = self.directory / "gh-cli-cache" / "snapshot.json"
        before = json.loads(snapshot.read_text())
        argv = ["api", "repos/o/r/issues/1", "--add-header", "authorization: Bearer test-token-add"]
        result = subprocess.run(["bash", "-c", 'exec gh "$@"', "test", *argv],
                                cwd="/tmp", env=self.env, input="payload\n",
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["argv"], argv)
        self.assertEqual([json.loads(line) for line in log.read_text().splitlines()], [initial, argv])
        self.assertEqual(json.loads(snapshot.read_text()), before)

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
