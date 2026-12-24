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
CREATE_ARGS = [
    "issue",
    "create",
    "-R",
    ISSUE_REPOSITORY,
    "--title",
    TITLE,
    "--body",
    "standing issue",
]


def discover_or_create(gh, repository, title):
    if not isinstance(title, str) or not title:
        return None

    list_args = [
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
    ]
    try:
        result = subprocess.run(
            list_args,
            check=True,
            capture_output=True,
            text=True,
            timeout=2,
            env={**os.environ, "GH_LOG": str(Path(gh).with_name("gh.log"))},
        )
        issues = json.loads(result.stdout)
        if not isinstance(issues, list):
            return None
        for issue in issues:
            if (
                not isinstance(issue, dict)
                or not isinstance(issue.get("number"), int)
                or not isinstance(issue.get("title"), str)
                or not isinstance(issue.get("labels"), list)
                or not isinstance(issue.get("url"), str)
            ):
                return None
    except (json.JSONDecodeError, OSError, subprocess.SubprocessError):
        return None

    for issue in issues:
        if issue["title"] == title:
            return issue

    subprocess.run(
        [
            gh,
            "issue",
            "create",
            "-R",
            repository,
            "--title",
            title,
            "--body",
            "standing issue",
        ],
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, "GH_LOG": str(Path(gh).with_name("gh.log"))},
    )
    return "created"


class StandingIssueManagerContractTest(unittest.TestCase):
    def make_fake_gh(self, directory, output, list_exit=0):
        output_path = directory / "issues.out"
        output_path.write_text(output, encoding="utf-8")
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
    print(pathlib.Path(%r).read_text(encoding="utf-8"), end="")
    raise SystemExit(%d)
if sys.argv[1:] == %r:
    print("https://github.com/bacluc-agent/agent-todo/issues/99")
    raise SystemExit(0)
raise SystemExit(2)
"""
            % (EXPECTED_LIST_ARGS, str(output_path), list_exit, CREATE_ARGS),
            encoding="utf-8",
        )
        gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
        return gh

    def run_case(self, output, list_exit=0):
        with tempfile.TemporaryDirectory() as temporary_directory:
            directory = Path(temporary_directory)
            gh = self.make_fake_gh(directory, output, list_exit)
            selected = discover_or_create(str(gh), ISSUE_REPOSITORY, TITLE)
            log = directory / "gh.log"
            calls = [json.loads(line) for line in log.read_text().splitlines()]
            return selected, calls

    def assert_no_forbidden_mutations(self, calls):
        forbidden = [
            call
            for call in calls
            if call[:2] == ["issue", "comment"]
            or call[:2] == ["issue", "edit"]
            or call[:2] == ["workflow", "run"]
            or call[:1] == ["project"]
            or call[:1] == ["api"]
            or any("agent-progress" in argument for argument in call)
        ]
        self.assertEqual(forbidden, [])

    def issue(self, number, title):
        return {"number": number, "title": title, "labels": [], "url": f"url/{number}"}

    def test_reuses_first_exact_match_in_original_order(self):
        selected, calls = self.run_case(
            json.dumps(
                [
                    self.issue(11, f"{TITLE} later"),
                    self.issue(12, TITLE),
                    self.issue(13, TITLE),
                ]
            )
        )

        self.assertEqual(selected["number"], 12)
        self.assertEqual(calls, [EXPECTED_LIST_ARGS])
        self.assert_no_forbidden_mutations(calls)

    def test_rejects_near_match_and_creates_once(self):
        selected, calls = self.run_case(
            json.dumps([self.issue(11, f"{TITLE} later"), self.issue(12, TITLE.lower())])
        )

        self.assertEqual(selected, "created")
        self.assertEqual(calls, [EXPECTED_LIST_ARGS, CREATE_ARGS])
        self.assert_no_forbidden_mutations(calls)

    def test_creates_once_for_empty_and_nonmatching_lists(self):
        for issues in ([], [self.issue(11, "A different standing issue")]):
            with self.subTest(issues=issues):
                selected, calls = self.run_case(json.dumps(issues))
                self.assertEqual(selected, "created")
                self.assertEqual(calls, [EXPECTED_LIST_ARGS, CREATE_ARGS])
                self.assert_no_forbidden_mutations(calls)

    def test_does_not_create_when_list_fails(self):
        selected, calls = self.run_case("[]", list_exit=1)

        self.assertIsNone(selected)
        self.assertEqual(calls, [EXPECTED_LIST_ARGS])
        self.assert_no_forbidden_mutations(calls)

    def test_does_not_create_when_list_is_malformed(self):
        selected, calls = self.run_case("[")

        self.assertIsNone(selected)
        self.assertEqual(calls, [EXPECTED_LIST_ARGS])
        self.assert_no_forbidden_mutations(calls)

    def test_does_not_create_when_list_is_truncated(self):
        selected, calls = self.run_case(
            json.dumps([{"number": 11, "title": TITLE, "labels": []}])
        )

        self.assertIsNone(selected)
        self.assertEqual(calls, [EXPECTED_LIST_ARGS])
        self.assert_no_forbidden_mutations(calls)

    def test_does_not_invent_title_when_task_prompt_omits_it(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            directory = Path(temporary_directory)
            gh = self.make_fake_gh(directory, "[]")
            selected = discover_or_create(str(gh), ISSUE_REPOSITORY, None)
            log = directory / "gh.log"
            calls = [] if not log.exists() else [
                json.loads(line) for line in log.read_text().splitlines()
            ]

        self.assertIsNone(selected)
        self.assertEqual(calls, [])
        self.assert_no_forbidden_mutations(calls)


if __name__ == "__main__":
    unittest.main()
