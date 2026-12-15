"""Pick the top-level supervisor and the supervised luna worker for a run.

A top-level-denied model (scripts/top-level-model-deny-list.txt) never runs as
the top-level agent. It runs one subagent level down as luna-worker, below a
different supervisor that does not match the shared deny-list.
"""

import argparse
import re
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).parent


def read_patterns(path):
    return [
        line.strip()
        for line in Path(path).read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def matches(model, patterns):
    return any(re.search(pattern, model) for pattern in patterns)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--selected", required=True)
    parser.add_argument("--available", required=True)
    parser.add_argument("--preferred", default="")
    parser.add_argument("--deny-list", default=str(SCRIPT_DIR / "model-deny-list.txt"))
    parser.add_argument(
        "--top-deny-list",
        default=str(SCRIPT_DIR / "top-level-model-deny-list.txt"),
    )
    args = parser.parse_args()

    shared_deny = read_patterns(args.deny_list)
    top_deny = read_patterns(args.top_deny_list)

    if not matches(args.selected, top_deny):
        print(f"{args.selected}\t")
        return 0

    available = Path(args.available).read_text().splitlines()
    for candidate in [args.preferred, *available]:
        candidate = candidate.strip()
        if not candidate or candidate == args.selected:
            continue
        if matches(candidate, top_deny) or matches(candidate, shared_deny):
            continue
        print(f"{candidate}\t{args.selected}")
        return 0

    print(
        f"No supervisor model for top-level-denied {args.selected}: "
        f"every candidate is missing, equal to the worker, or deny-listed.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
