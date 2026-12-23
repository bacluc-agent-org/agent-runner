import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path


ISSUE_REPOSITORY = "bacluc-agent/agent-todo"
TITLE = "Standing Task: improve the standing issue manager"
EXPECTED_LIST_ARGS = [
    "issue",
    "list",
    "-R",
    ISSUE_REPOSITORY,
    "--state",
    "open",
    "--search",
    f"{TITLE} in:title",
    "--json",
    "number,title,labels,url",
]
MUTATING_PREFIXES = (
    ("issue", "create"),
    ("issue", "edit"),
    ("project",),
    ("workflow", "run"),
    ("api",),
)


def discover_issue(gh, repository, title):
    result = subprocess.run(
        [
            gh,
            "issue",
            "list",
            "-R",
            repository,
            "--state",
            "open",
            "--search",
            f"{title} in:title",
            "--json",
            "number,title,labels,url",
        ],
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, "GH_LOG": str(Path(gh).with_name("gh.log"))},
    )
    for issue in json.loads(result.stdout):
        if issue["title"] == title:
            return issue
    return None


class StandingIssueManagerContractTest(unittest.TestCase):
    def make_fake_gh(self, issues):
        directory = Path(tempfile.mkdtemp())
        output = directory / "issues.json"
        output.write_text(json.dumps(issues), encoding="utf-8")
        gh = directory / "gh"
        gh.write_text(
            """#!/usr/bin/env python3
import json
import os
import pathlib
import sys

pathlib.Path(os.environ["GH_LOG"]).open("a", encoding="utf-8").write(
    json.dumps(sys.argv[1:]) + "\\n"
)
if sys.argv[1:] == %r:
    print(pathlib.Path(%r).read_text(encoding="utf-8"))
    raise SystemExit(0)
raise SystemExit(2)
"""
            % (EXPECTED_LIST_ARGS, str(output)),
            encoding="utf-8",
        )
        gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
        return directory, gh

    def read_calls(self, directory):
        log = directory / "gh.log"
        return [json.loads(line) for line in log.read_text().splitlines()]

    def assert_no_mutations(self, calls):
        self.assertFalse(
            [
                call
                for call in calls
                if any(call[: len(prefix)] == list(prefix) for prefix in MUTATING_PREFIXES)
            ]
        )

    def test_reuses_first_exact_match_and_makes_no_mutating_calls(self):
        issues = [
            {"number": 11, "title": f"{TITLE} later", "labels": [], "url": "url/11"},
            {"number": 12, "title": TITLE, "labels": [], "url": "url/12"},
            {"number": 13, "title": TITLE, "labels": [], "url": "url/13"},
        ]
        directory, gh = self.make_fake_gh(issues)

        selected = discover_issue(str(gh), ISSUE_REPOSITORY, TITLE)

        self.assertEqual(selected["number"], 12)
        calls = self.read_calls(directory)
        self.assertEqual(calls, [EXPECTED_LIST_ARGS])
        self.assert_no_mutations(calls)

    def test_no_exact_match_decides_to_create_without_creating(self):
        directory, gh = self.make_fake_gh(
            [
                {"number": 11, "title": f"{TITLE} later", "labels": [], "url": "url/11"},
                {"number": 12, "title": "A different standing issue", "labels": [], "url": "url/12"},
            ]
        )

        selected = discover_issue(str(gh), ISSUE_REPOSITORY, TITLE)

        self.assertIsNone(selected)
        calls = self.read_calls(directory)
        self.assertEqual(calls, [EXPECTED_LIST_ARGS])
        self.assert_no_mutations(calls)


if __name__ == "__main__":
    unittest.main()
