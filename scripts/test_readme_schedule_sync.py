import re
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
README = ROOT / "README.md"
SCHEDULE_CLAIM = re.compile(r"(hourly|every \d+ hours?),? at (?:minute )?:?(\d{1,2})\b")


def canonical_phrase(cron: str) -> str | None:
    minute, hour = cron.split()[:2]
    if not minute.isdigit():
        return None
    if hour == "*":
        return f"hourly at :{int(minute):02d}"
    every = re.fullmatch(r"\*/(\d+)", hour)
    return f"every {every.group(1)} hours at :{int(minute):02d}" if every else None


def parse_cron(name: str) -> str | None:
    match = re.search(r'- cron: "([^"]+)"', (WORKFLOWS / name).read_text())
    return match.group(1) if match else None


@pytest.mark.parametrize(
    "name",
    [
        "refine-issues.yml",
        "hourly-issue.yml",
        "kanban-manager.yml",
        "review-fixes.yml",
        "standing-issue-manager.yml",
    ],
)
def test_readme_names_the_schedule_of_each_cron_workflow(name: str) -> None:
    cron = parse_cron(name)
    assert cron, f"expected {name} to declare a cron schedule"
    phrase = canonical_phrase(cron)
    assert phrase, f"cron {cron!r} of {name} is unsupported"
    assert phrase in README.read_text(), f"README.md is missing {phrase!r}"


def test_readme_names_every_cron_workflow() -> None:
    readme = README.read_text()
    for path in WORKFLOWS.iterdir():
        if path.is_file() and parse_cron(path.name):
            assert path.name in readme, f"README.md is missing {path.name}"


def test_readme_has_no_stale_schedule_claims() -> None:
    valid = {
        phrase
        for path in WORKFLOWS.iterdir()
        if path.is_file()
        and (cron := parse_cron(path.name))
        and (phrase := canonical_phrase(cron))
    }
    for match in SCHEDULE_CLAIM.finditer(README.read_text()):
        claim = f"{match.group(1)} at :{int(match.group(2)):02d}"
        assert claim in valid, f"README.md claims {match.group(0)!r}"
