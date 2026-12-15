"""Validate the invariants of model-deny-list.txt and top-level-model-deny-list.txt.

hourly-issue.yml, opencode.yml and refine-issues.yml feed the shared file to
`grep -Ev -f`, so every line is a live extended regex: a blank line would
match every model and deny everything, an invalid pattern would make grep
itself fail at runtime, and a pipe in a comment would create alternation
that could deny a valid model. The top-level list adds the subset rule.
"""

import re
import subprocess
from pathlib import Path

DENY_LIST = Path(__file__).parent / "model-deny-list.txt"
TOP_LEVEL_DENY_LIST = Path(__file__).parent / "top-level-model-deny-list.txt"
DENY_LISTS = (DENY_LIST, TOP_LEVEL_DENY_LIST)


def read_lines(path=DENY_LIST):
    return path.read_text().splitlines()


def is_denied(model):
    result = subprocess.run(
        ["grep", "-Ev", "-f", str(DENY_LIST)],
        input=model,
        capture_output=True,
        text=True,
    )
    return result.returncode == 1


def test_no_blank_lines():
    for path in DENY_LISTS:
        lines = read_lines(path)
        assert lines
        assert all(line.strip() for line in lines)


def test_every_line_compiles_as_regex():
    for path in DENY_LISTS:
        for line in read_lines(path):
            re.compile(line)


def test_comment_lines_contain_no_pipe():
    for path in DENY_LISTS:
        for line in read_lines(path):
            if line.lstrip().startswith("#"):
                assert "|" not in line


def test_top_level_deny_list_is_subset_of_shared_deny_list():
    shared = set(read_lines())
    for line in read_lines(TOP_LEVEL_DENY_LIST):
        if line.lstrip().startswith("#"):
            continue
        assert line in shared, f"{line} must also appear in model-deny-list.txt"


def test_denies_every_gpt_6_luna_variant():
    for model in [
        "openai/gpt-6-luna",
        "openai/gpt-6-luna-fast",
        "openai/gpt-6-luna-preview",
        "opencode-go-openai/gpt-6-luna",
        "opencode-go-openai-2/gpt-6-luna",
    ]:
        assert is_denied(model), f"{model} must be deny-listed"


def test_keeps_gpt_5_6_luna():
    for model in [
        "openai/gpt-5.6-luna",
        "opencode-go-openai/gpt-5.6-luna",
    ]:
        assert not is_denied(model), f"{model} must be kept"


def test_denies_recursive_flint_v1_0_and_keeps_neighboring_models():
    for model in [
        "openrouter/recursive/flint-v1.0:free",
        "openrouter/recursive/flint-v1.0",
    ]:
        assert is_denied(model), f"{model} must be deny-listed"

    for model in [
        "openrouter/recursive/flint-v1.01:free",
        "openrouter/recursive/flint-v1.0-preview:free",
        "openrouter/recursive/flint-v1.1:free",
        "openrouter/other/flint-v1.0:free",
    ]:
        assert not is_denied(model), f"{model} must be kept"
