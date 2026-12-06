"""Validate that AGENTS.md prefers simple local debugging.

When a coordinator or model run gets stuck, the guidance must point agents
at local debugging (opencode-auto-resume, nested opencode run sessions,
in-repo plugins) instead of building CI-dependent detection or waiting for
a CI job.
"""

from pathlib import Path

AGENTS_MD = Path(__file__).parent.parent / "AGENTS.md"


def test_agents_md_prefers_local_debugging():
    text = AGENTS_MD.read_text()
    for needle in [
        "opencode-auto-resume",
        "nested",
        "local debugging",
        "do not wait for a CI job",
    ]:
        assert needle in text, f"AGENTS.md must contain {needle!r}"
