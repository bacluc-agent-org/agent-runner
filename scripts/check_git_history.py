import argparse
import re
import subprocess
import sys
from collections.abc import Callable


RULES = ("linear", "fast-forward", "duplicate-patch", "already-upstream", "empty", "subject-style", "no-followup")
SUBJECT_PATTERN = re.compile(r"^(feat|fix|refactor|docs|test|chore|perf|build|ci|style|revert)(\([a-z0-9./-]+\))?: .+")
FORBIDDEN = (
    "wip",
    "fixup!",
    "squash!",
    "amend",
    "address review",
    "address feedback",
    "address comments",
    "follow-up",
    "follow up",
    "oops",
    "as requested",
    'revert "',
    "cherry-pick",
    "pushed fix",
    "cleanup",
)


def git(repo: str, *arguments: str, check: bool = True) -> str:
    result = subprocess.run(["git", *arguments], cwd=repo, check=check, capture_output=True, text=True)
    if check:
        return result.stdout.strip()
    return result.stdout.strip()


def commits(repo: str, revision_range: str) -> list[str]:
    return git(repo, "rev-list", "--reverse", revision_range).splitlines()


def patch_id(repo: str, sha: str) -> str:
    result = subprocess.run(["git", "show", sha], cwd=repo, check=True, capture_output=True, text=True)
    patch = subprocess.run(["git", "patch-id", "--stable"], input=result.stdout, check=True, capture_output=True, text=True).stdout.split()
    return patch[0] if patch else sha


def violation(rule: str, sha: str, detail: str) -> tuple[str, str, str]:
    return rule, sha, detail


def check_linear(repo: str, base: str, head: str, history: list[str]) -> list[tuple[str, str, str]]:
    if git(repo, "rev-list", "--merges", f"{base}..{head}"):
        return [violation("linear", head, "merge commit found")]
    return []


def check_fast_forward(repo: str, base: str, head: str, history: list[str]) -> list[tuple[str, str, str]]:
    result = subprocess.run(["git", "merge-base", "--is-ancestor", base, head], cwd=repo)
    return [] if result.returncode == 0 else [violation("fast-forward", head, "base is not an ancestor of head")]


def check_duplicate_patch(repo: str, base: str, head: str, history: list[str]) -> list[tuple[str, str, str]]:
    seen: dict[str, str] = {}
    violations = []
    for sha in history:
        current = patch_id(repo, sha)
        if current in seen:
            violations.append(violation("duplicate-patch", sha, f"same patch as {seen[current][:7]}"))
        else:
            seen[current] = sha
    return violations


def check_already_upstream(repo: str, base: str, head: str, history: list[str]) -> list[tuple[str, str, str]]:
    upstream = {patch_id(repo, sha): sha for sha in commits(repo, base)}
    return [violation("already-upstream", sha, f"same patch as {upstream[patch_id(repo, sha)][:7]}") for sha in history if patch_id(repo, sha) in upstream]


def check_empty(repo: str, base: str, head: str, history: list[str]) -> list[tuple[str, str, str]]:
    return [violation("empty", sha, "commit has no changed files") for sha in history if not git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", sha)]


def check_subject_style(repo: str, base: str, head: str, history: list[str]) -> list[tuple[str, str, str]]:
    violations = []
    for sha in history:
        subject = git(repo, "show", "-s", "--format=%s", sha)
        if len(subject) > 72 or subject.endswith("…") or not SUBJECT_PATTERN.fullmatch(subject):
            violations.append(violation("subject-style", sha, f"invalid subject: {subject}"))
    return violations


def check_no_followup(repo: str, base: str, head: str, history: list[str]) -> list[tuple[str, str, str]]:
    violations = []
    for sha in history:
        subject = git(repo, "show", "-s", "--format=%s", sha)
        lowered = subject.casefold()
        if subject.casefold().startswith("agent-run: automated commit") or any(term in lowered for term in FORBIDDEN):
            violations.append(violation("no-followup", sha, f"forbidden follow-up wording: {subject}"))
    return violations


def resolve_base(repo: str, requested: str | None) -> str:
    if requested:
        return requested
    for candidate in ("origin/HEAD", "origin/main", "origin/devel"):
        if subprocess.run(["git", "rev-parse", "--verify", candidate], cwd=repo, capture_output=True).returncode == 0:
            return candidate
    raise ValueError("no base ref found; pass --base")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Validate pushed Git history before opening a pull request.")
    parser.add_argument("--base", help="base ref (default: origin/HEAD, origin/main, or origin/devel)")
    parser.add_argument("--head", default="HEAD", help="head ref (default: HEAD)")
    parser.add_argument("--repo", default=".", help="Git repository (default: current directory)")
    for rule in RULES:
        parser.epilog = f"Rules: {', '.join(RULES)}"
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        base = resolve_base(args.repo, args.base)
        history = commits(args.repo, f"{base}..{args.head}")
        checks: list[Callable[[str, str, str, list[str]], list[tuple[str, str, str]]]] = [
            check_linear,
            check_fast_forward,
            check_duplicate_patch,
            check_already_upstream,
            check_empty,
            check_subject_style,
            check_no_followup,
        ]
        violations = [item for check in checks for item in check(args.repo, base, args.head, history)]
    except (subprocess.CalledProcessError, ValueError) as error:
        print(f"fast-forward {args.head[:7]} {error}")
        return 1
    for rule, sha, detail in violations:
        print(f"{rule} {sha[:7]} {detail}")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
