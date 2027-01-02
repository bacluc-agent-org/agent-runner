import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).parents[1]
HELPER = ROOT / "scripts/standing_issue_discovery.ts"


def run_helper(title, listed, create=False, create_output="https://github.com/example/issues/1"):
    with tempfile.TemporaryDirectory() as directory:
        log = Path(directory) / "args.jsonl"
        fake_gh = Path(directory) / "gh"
        fake_gh.write_text(
            f"""#!/usr/bin/env python3
import json
import os
import pathlib
import sys
log = pathlib.Path(os.environ["GH_LOG"])
with log.open("a") as stream:
    stream.write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1:2] == ["issue"] and sys.argv[2:3] == ["list"]:
    print(json.dumps({json.dumps(listed)}))
elif sys.argv[1:2] == ["issue"] and sys.argv[2:3] == ["create"]:
    print({create_output!r})
""",
            encoding="utf-8",
        )
        fake_gh.chmod(0o755)
        environment = os.environ | {
            "ISSUE_REPOSITORY": "example/issues",
            "GH_LOG": str(log),
            "PATH": f"{directory}:{os.environ['PATH']}",
        }
        command = [
            "node",
            "--experimental-strip-types",
            str(HELPER),
            "--title",
            title,
        ]
        if create:
            command.append("--create")
        result = subprocess.run(
            command, cwd=ROOT, env=environment, capture_output=True, text=True
        )
        calls = [
            json.loads(line)
            for line in log.read_text(encoding="utf-8").splitlines()
        ]
        return result, calls


class StandingIssueDiscoveryTest(unittest.TestCase):
    def test_reuses_first_exact_title_as_one_argument_without_shell_side_effects(
        self,
    ):
        template = """Quoted 'title' "$(touch {sentinel})" && echo unsafe"""
        with tempfile.TemporaryDirectory() as directory:
            sentinel = Path(directory) / "side-effect"
            title = template.replace("{sentinel}", str(sentinel))
            result, calls = run_helper(
                title,
                [
                    {
                        "number": 16,
                        "title": f"Near match {title}",
                        "labels": [],
                        "url": "u16",
                    },
                    {"number": 17, "title": title, "labels": [], "url": "u17"},
                    {"number": 18, "title": title, "labels": [], "url": "u18"},
                ],
                create=True,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["action"], "reuse")
            self.assertEqual(json.loads(result.stdout)["issue"]["number"], 17)
            self.assertFalse(sentinel.exists())
            self.assertEqual(
                calls,
                [
                    [
                        "issue",
                        "list",
                        "-R",
                        "example/issues",
                        "--state",
                        "open",
                        "--search",
                        f"{title} in:title",
                        "--json",
                        "number,title,labels,url",
                    ]
                ],
            )

    def test_reuses_first_exact_match_and_uses_mandated_list_arguments(self):
        result, calls = run_helper(
            "Exact title",
            [
                {"number": 7, "title": "Exact title", "labels": [], "url": "u7"},
                {"number": 8, "title": "Exact title", "labels": [], "url": "u8"},
                {
                    "number": 9,
                    "title": "Exact title with suffix",
                    "labels": [],
                    "url": "u9",
                },
            ],
            create=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["issue"]["number"], 7)
        self.assertEqual(
            [call for call in calls if call[:3] == ["issue", "create", "-R"]],
            [],
        )
        self.assertEqual(
            calls,
            [
                [
                    "issue",
                    "list",
                    "-R",
                    "example/issues",
                    "--state",
                    "open",
                    "--search",
                    "Exact title in:title",
                    "--json",
                    "number,title,labels,url",
                ]
            ],
        )

    def test_explicit_create_runs_once_after_a_complete_miss(self):
        result, calls = run_helper("New title", [], create=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["action"], "create")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1], ["issue", "create", "-R", "example/issues", "--title", "New title"])

    def test_missing_exact_match_without_explicit_create_does_not_create(self):
        result, calls = run_helper("Missing", [])
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertNotIn('"action"', result.stdout + result.stderr)
        self.assertEqual(
            calls,
            [
                [
                    "issue",
                    "list",
                    "-R",
                    "example/issues",
                    "--state",
                    "open",
                    "--search",
                    "Missing in:title",
                    "--json",
                    "number,title,labels,url",
                ]
            ],
        )

    def test_malformed_or_truncated_discovery_fails_closed(self):
        malformed, malformed_calls = run_helper("Title", [{"number": 1}])
        self.assertNotEqual(malformed.returncode, 0)
        self.assertEqual(len(malformed_calls), 1)

        truncated, truncated_calls = run_helper(
            "Title",
            [
                {"number": number, "title": f"Title {number}", "labels": [], "url": f"u{number}"}
                for number in range(30)
            ],
            create=True,
        )
        self.assertNotEqual(truncated.returncode, 0)
        self.assertEqual(len(truncated_calls), 1)


if __name__ == "__main__":
    unittest.main()
