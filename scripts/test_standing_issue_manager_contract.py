import re
import unittest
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
        self.normalized_prompt = re.sub(r"\s+", " ", self.prompt)

    def test_workflow_prompt_renders_configured_manager_inputs(self):
        self.assertIn("example-owner", self.prompt)
        self.assertIn("42", self.prompt)
        self.assertIn("example/issues", self.prompt)
        self.assertIn("3", self.prompt)
        self.assertIn(
            "The prompt does not supply an issue title", self.normalized_prompt
        )

    def test_missing_canonical_title_fails_closed(self):
        self.assertIn(
            "If the canonical issue or its title cannot be read unambiguously, "
            "fail closed for that item.",
            self.normalized_prompt,
        )
        self.assertIn(
            "A missing exact match is a failed identity check: do not alter the "
            "project or dispatch work for that item.",
            self.normalized_prompt,
        )
        self.assertNotIn(
            "A missing exact match is a failed identity check: create",
            self.normalized_prompt,
        )

    def test_exact_title_policy_preserves_reuse_and_explicit_create(self):
        self.assertIn(
            "reuse only the first entry whose `title` exactly equals the "
            "requested title",
            self.normalized_prompt,
        )
        self.assertIn(
            "If a different task prompt explicitly supplies a non-empty exact "
            "title for issue creation, create at most one issue",
            self.normalized_prompt,
        )
        self.assertIn(
            "Never create a replacement when the first exact match is found",
            self.normalized_prompt,
        )

    def test_prompt_only_harness_uses_the_actual_manager_sources(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        agent = AGENT.read_text(encoding="utf-8")

        self.assertLess(self.prompt.index("Manage the standing-issues"), len(self.prompt))
        self.assertIn("The project has one status: `backlog`.", self.prompt)
        self.assertIn(
            "The manager must not post or edit issue comments", self.prompt
        )
        self.assertIn("issue title from", workflow)
        self.assertIn("## Issue discovery", agent)


if __name__ == "__main__":
    unittest.main()
