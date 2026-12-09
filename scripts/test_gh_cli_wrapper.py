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
        marker = Path(directory) / "marker.md"
        marker.write_text("<!-- agent-progress -->\n")
        result = subprocess.run(
            ["bash", "-c", 'gh issue edit 1 -R bacluc-agent-org/r --body-file "$0"', str(marker)],
            cwd=directory, env=env, input="", capture_output=True, text=True)
        assert result.returncode != 0
        assert "gh cli wrapper:" in result.stderr
        assert not log.exists()
        argv = ["issue", "edit", "1", "-R", "bacluc-agent-org/r", "--body", "## Goal\nship"]
        result = subprocess.run(["bash", "-c", 'exec gh "$@"', "test", *argv],
                                cwd=directory, env=env, input="", capture_output=True, text=True)
        assert result.returncode == 23, result.stderr
        assert json.loads(result.stdout) == {"argv": argv, "stdin": ""}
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

    def call(self, argv, allowed=True, stdin="payload\n", **env):
        log = Path(self.env["TEST_LOG"])
        log.unlink(missing_ok=True)
        result = subprocess.run(["bash", "-c", 'exec gh "$@"', "test", *argv],
                                cwd="/tmp", env=dict(self.env, **env), input=stdin,
                                capture_output=True, text=True)
        if allowed:
            self.assertEqual(result.returncode, int(env.get("TEST_STATUS", "0")), result.stderr)
            self.assertEqual(json.loads(result.stdout), {"argv": argv, "stdin": stdin})
            self.assertEqual(result.stderr, "backend stderr\n")
            self.assertEqual(log.read_text().splitlines(), [json.dumps(argv)])
        else:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("gh cli wrapper:", result.stderr)
            self.assertFalse(log.exists(), result.stdout)
        return result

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

    def test_progress_report_issue_body(self):
        directory = self.directory
        report = directory / "report.md"
        report.write_text("<!-- agent-progress -->\n### Management summary\n")
        heading = directory / "heading.md"
        heading.write_text("### Management summary\nprogress\n")
        tenth = directory / "tenth.md"
        tenth.write_text("\n".join(["line"] * 9 + ["### Management summary"]))
        eleventh = directory / "eleventh.md"
        eleventh.write_text("\n".join(["line"] * 10 + ["### Management summary"]))
        clean = directory / "clean.md"
        clean.write_text("## Goal\nship it\n")
        bom_heading = directory / "bom-heading.md"
        bom_heading.write_text("\ufeff### Management summary\nprogress\n")
        report_input = directory / "report.json"
        report_input.write_text(json.dumps({"body": report.read_text()}))
        clean_input = directory / "clean.json"
        clean_input.write_text(json.dumps({"body": clean.read_text()}))
        array_input = directory / "array.json"
        array_input.write_text("[]")
        number_input = directory / "number.json"
        number_input.write_text('{"body": 1}')
        invalid_input = directory / "invalid.json"
        invalid_input.write_text("{")

        denied = (
            (["issue", "edit", "1", "-R", "BacLuc/r", "--body", report.read_text()], "payload\n"),
            (["issue", "edit", "1", "-R", "BacLuc/r", "--body-file", str(report)], "payload\n"),
            (["issue", "edit", "1", "-R", "BacLuc/r", "--body-file", "-"], report.read_text()),
            (["issue", "edit", "1", "-R", "BacLuc/r", "-F-"], report.read_text()),
            (["issue", "edit", "1", "-R", "BacLuc/r", "--body", heading.read_text()], "payload\n"),
            (["issue", "edit", "1", "-R", "BacLuc/r", "--body", tenth.read_text()], "payload\n"),
            (["issue", "edit", "1", "-R", "BacLuc/r", "--body", "<!-- agent-progress: x -->\n"], "payload\n"),
            (["issue", "edit", "1", "-R", "BacLuc/r", "--body", "\ufeff<!-- agent-progress -->\n"], "payload\n"),
            (["issue", "edit", "1", "-R", "BacLuc/r", "--body-file", str(bom_heading)], "payload\n"),
            (["issue", "create", "-R", "BacLuc/r", "--body-file", str(report)], "payload\n"),
            (["issue", "new", "-R", "BacLuc/r", "--body", report.read_text()], "payload\n"),
            (["api", "repos/BacLuc/r/issues/1", "-XPATCH", "-F", f"body=@{report}"], "payload\n"),
            (["api", "repos/BacLuc/r/issues/1", "-XPATCH", "-f", f"body=@{report}"], "payload\n"),
            (["api", "repos/BacLuc/r/issues", "-f", f"body={report.read_text()}"], "payload\n"),
            (["api", "repos/BacLuc/r/issues/1", "-XPATCH", "--input", str(report_input)], "payload\n"),
            (["api", "repos/BacLuc/r/issues/1", "-XPATCH", "--input", "-"], report_input.read_text()),
            (["api", "repos/BacLuc/r/issues/1", "-XPATCH", "-F", "body=@-"], report.read_text()),
            (["api", "repos/BacLuc/r/issues/1", "-XPATCH", "--input", str(invalid_input)], "payload\n"),
            (["api", "repos/BacLuc/r/issues/1", "-XPATCH", "--input", str(array_input)], "payload\n"),
            (["api", "repos/BacLuc/r/issues/1", "-XPATCH", "--input", str(number_input)], "payload\n"),
            (["issue", "edit", "1", "-R", "BacLuc/r", "--body-file", str(directory / "missing.md")], "payload\n"),
            (["issue", "edit", "1", "-R", "BacLuc/r", "--body-file", str(directory)], "payload\n"),
            (["api", "repos/BacLuc/r/issues/1", "-XPATCH", "-F", "body=@"], "payload\n"),
        )
        for index, (argv, stdin) in enumerate(denied):
            result = self.call(argv, False, stdin=stdin)
            if index == 0:
                self.assertIn("gh cli wrapper:", result.stderr)
                self.assertIn("repos/<owner>/<repo>/issues/comments/<id>", result.stderr)
                self.assertIn("only when the task asks", result.stderr)

        self.call(["api", "-XPATCH", "repos/BacLuc/r/issues/comments/1", "-F", f"body=@{report}"])
        self.call(["api", "repos/BacLuc/r/issues/1/comments", "-XPOST", "-f", f"body=@{report}"])
        self.call(["issue", "comment", "1", "-R", "BacLuc/r", "--body-file", str(report)])
        self.call(["issue", "edit", "1", "-R", "BacLuc/r", "--body", clean.read_text()])
        self.call(["issue", "edit", "1", "-R", "BacLuc/r", "--body", "\ufeff## Goal\nship it\n"])
        self.call(["issue", "edit", "1", "-R", "BacLuc/r", "--body",
                   "inline `<!-- agent-progress -->` mention"])
        self.call(["issue", "edit", "1", "-R", "BacLuc/r", "--add-label", "x"])
        self.call(["issue", "edit", "1", "-R", "BacLuc/r", "--body", eleventh.read_text()])
        self.call(["issue", "edit", "1", "-R", "BacLuc/r", "--body-file", "-"],
                  stdin=clean.read_text(), TEST_STATUS="17")
        self.call(["api", "repos/BacLuc/r/issues/1", "-XPATCH", "--input", str(clean_input)])
        self.call(["api", "repos/BacLuc/r/issues/1", "-XPATCH", "--input", "-"],
                  stdin=clean_input.read_text())
        self.call(["api", "repos/BacLuc/r/issues/1", "-XPATCH", "-F", "body=clean"])
        self.call(["api", "repos/BacLuc/r/issues/1", "-XGET"])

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
