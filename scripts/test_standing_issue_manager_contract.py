import re
import unittest
from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).parents[1]
WORKFLOW = ROOT / ".github/workflows/standing-issue-manager.yml"
AGENT = ROOT / ".opencode/agent/standing-issue-manager.md"


def workflow_prompt(values):
    lines = WORKFLOW.read_text(encoding="utf-8").splitlines()
    start = next(
        index for index, line in enumerate(lines) if line.strip() == "prompt: >-"
    )
    prompt_lines = []
    for line in lines[start + 1 :]:
        if not line.startswith("        "):
            break
        prompt_lines.append(line[8:])
    prompt = "\n".join(prompt_lines)
    return re.sub(
        r"\$\{\{\s*vars\.([A-Z_]+)(?:\s*\|\|\s*([^}]+))?\s*\}\}",
        lambda match: values.get(match.group(1), match.group(2) or ""),
        prompt,
    )


def manager_prompt(values):
    return workflow_prompt(values) + "\n\n" + AGENT.read_text(encoding="utf-8")


@dataclass(frozen=True)
class DiscoveryContract:
    title_is_supplied: bool
    fail_closed_without_title: bool
    exact_match_reuse: bool
    explicit_title_creation: bool


def parse_discovery_contract(prompt):
    normalized = re.sub(r"\s+", " ", prompt)
    return DiscoveryContract(
        title_is_supplied=not re.search(
            r"The prompt does not supply an issue title", normalized
        ),
        fail_closed_without_title=bool(
            re.search(
                r"If the canonical issue or its title cannot be read unambiguously, "
                r"fail closed for that item",
                normalized,
            )
        ),
        exact_match_reuse=bool(
            re.search(
                r"reuse only the first entry whose `title` exactly equals the "
                r"requested title",
                normalized,
            )
        ),
        explicit_title_creation=bool(
            re.search(
                r"If a different task prompt explicitly supplies a non-empty exact "
                r"title for issue creation, create at most one issue only after a "
                r"successful complete discovery with no exact match",
                normalized,
            )
        ),
    )


def discover_issue(contract, requested_title, issues):
    if not requested_title and (
        not contract.title_is_supplied or contract.fail_closed_without_title
    ):
        return ("fail-closed", None)

    exact_matches = [
        issue for issue in issues if issue.get("title") == requested_title
    ]
    if exact_matches and contract.exact_match_reuse:
        return ("reuse", exact_matches[0])
    if not exact_matches and requested_title and contract.explicit_title_creation:
        return ("create", {"title": requested_title})
    return ("fail-closed", None)


class StandingIssueManagerPromptContractTest(unittest.TestCase):
    def setUp(self):
        self.prompt = manager_prompt(
            {
                "PROJECT_OWNER": "example-owner",
                "STANDING_PROJECT_NUMBER": "42",
                "ISSUE_REPOSITORY": "example/issues",
                "MAX_AGENT_DISPATCHES": "3",
            }
        )
        self.contract = parse_discovery_contract(self.prompt)

    def test_workflow_prompt_renders_configured_manager_inputs(self):
        action, issue = discover_issue(
            self.contract,
            "",
            [{"title": "Standing issue from project content"}],
        )
        self.assertEqual(("fail-closed", None), (action, issue))

    def test_missing_canonical_title_fails_closed(self):
        action, issue = discover_issue(
            self.contract,
            "",
            [{"title": "A canonical title"}],
        )
        self.assertEqual("fail-closed", action)
        self.assertIsNone(issue)

    def test_exact_title_policy_preserves_reuse_and_explicit_create(self):
        issues = [
            {"number": 7, "title": "Exact title"},
            {"number": 8, "title": "Exact title"},
            {"number": 9, "title": "Exact title with suffix"},
        ]
        action, issue = discover_issue(self.contract, "Exact title", issues)
        self.assertEqual("reuse", action)
        self.assertEqual(7, issue["number"])

        action, issue = discover_issue(
            self.contract, "Title that does not exist", issues
        )
        self.assertEqual(("create", {"title": "Title that does not exist"}), (action, issue))

    def test_prompt_only_harness_uses_the_actual_manager_sources(self):
        self.assertFalse(self.contract.title_is_supplied)
        self.assertTrue(self.contract.fail_closed_without_title)
        self.assertTrue(self.contract.exact_match_reuse)
        self.assertTrue(self.contract.explicit_title_creation)


if __name__ == "__main__":
    unittest.main()
