from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory


SCRIPT = Path(__file__).with_name("check_git_history.py")


def git(directory, *arguments, check=True):
    return run(["git", *arguments], cwd=directory, check=check, capture_output=True, text=True)


def repository():
    directory = TemporaryDirectory()
    git(directory.name, "init", "-q")
    git(directory.name, "config", "user.name", "Test User")
    git(directory.name, "config", "user.email", "test@example.com")
    return directory


def commit(directory, subject, filename="file.txt", content=None):
    path = Path(directory) / filename
    path.write_text(content if content is not None else subject)
    git(directory, "add", filename)
    git(directory, "commit", "-qm", subject)
    return git(directory, "rev-parse", "HEAD").stdout.strip()


def check(directory, *arguments):
    return run(["python3", str(SCRIPT), "--repo", directory, *arguments], capture_output=True, text=True)


def test_clean_history_explicit_refs_and_help():
    with repository() as directory:
        base = commit(directory, "feat: create file")
        head = commit(directory, "fix: update file", content="updated")
        result = check(directory, "--base", base, "--head", head)
        assert result.returncode == 0
        assert result.stdout == ""
        help_result = run(["python3", str(SCRIPT), "--help"], capture_output=True, text=True)
        assert help_result.returncode == 0
        for rule in ("linear", "fast-forward", "duplicate-patch", "already-upstream", "empty", "subject-style", "no-followup"):
            assert rule in help_result.stdout


def test_linear_history_violation():
    with repository() as directory:
        base = commit(directory, "feat: base")
        git(directory, "checkout", "-qb", "side")
        commit(directory, "fix: side", filename="side.txt")
        git(directory, "checkout", "-q", "-b", "branch", base)
        commit(directory, "fix: branch", filename="branch.txt")
        git(directory, "merge", "--no-ff", "side", "-m", "merge")
        result = check(directory, "--base", base)
        assert result.returncode == 1
        assert "linear " in result.stdout


def test_base_ancestry_violation():
    with repository() as directory:
        first = commit(directory, "feat: first")
        second = commit(directory, "fix: second", filename="second.txt")
        git(directory, "checkout", "-q", "-b", "unrelated", first)
        commit(directory, "fix: unrelated", filename="unrelated.txt")
        result = check(directory, "--base", second)
        assert result.returncode == 1
        assert "fast-forward " in result.stdout


def test_duplicate_patch_id_violation():
    with repository() as directory:
        base = commit(directory, "feat: base")
        original = commit(directory, "fix: change", content="changed")
        git(directory, "revert", "--no-edit", original)
        git(directory, "cherry-pick", original)
        result = check(directory, "--base", base)
        assert result.returncode == 1
        assert "duplicate-patch " in result.stdout


def test_already_upstream_patch_violation():
    with repository() as directory:
        commit(directory, "feat: base")
        upstream = commit(directory, "fix: upstream", filename="upstream.txt")
        git(directory, "branch", "upstream", upstream)
        base = upstream
        git(directory, "checkout", "-q", "-b", "branch", base)
        git(directory, "revert", "--no-edit", upstream)
        git(directory, "cherry-pick", upstream)
        result = check(directory, "--base", base)
        assert result.returncode == 1
        assert "already-upstream " in result.stdout


def test_empty_commit_violation():
    with repository() as directory:
        base = commit(directory, "feat: base")
        empty = commit(directory, "fix: empty", content="changed")
        git(directory, "commit", "--allow-empty", "-qm", "fix: empty second")
        result = check(directory, "--base", base)
        assert result.returncode == 1
        assert f"empty {empty[:7]}" not in result.stdout
        assert "empty " in result.stdout


def test_subject_style_and_followup_violations():
    with repository() as directory:
        base = commit(directory, "feat: base")
        commit(directory, "address review: fix this", filename="review.txt")
        commit(directory, "this subject is not conventional", filename="style.txt")
        result = check(directory, "--base", base)
        assert result.returncode == 1
        assert "subject-style " in result.stdout
        assert "no-followup " in result.stdout


def test_default_base_fallback_and_multiple_violations():
    with repository() as directory:
        base = commit(directory, "feat: base")
        commit(directory, "agent-run: automated commit for issue #1", filename="bad.txt")
        git(directory, "remote", "add", "origin", "https://example.invalid/repo.git")
        git(directory, "update-ref", "refs/remotes/origin/main", base)
        result = check(directory)
        assert result.returncode == 1
        assert len(result.stdout.splitlines()) >= 2
        assert all(len(line.split(" ", 2)) == 3 for line in result.stdout.splitlines())
