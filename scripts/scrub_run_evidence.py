#!/usr/bin/env python3
"""Redact raw job secrets from files staged as run evidence."""

from collections.abc import Mapping, Sequence
import json
import os
import re
import sys
from pathlib import Path

SECRET_NAME = re.compile(r"(?:TOKEN|SECRET|PASSWORD|KEY|AUTH|CREDENTIAL|CLIENT_ID|CONFIG_CONTENT)", re.IGNORECASE)


def _nested_secrets(value: object, key: str, secrets: set[str]) -> None:
    if isinstance(value, Mapping):
        for child_key, child_value in value.items():
            _nested_secrets(child_value, str(child_key), secrets)
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for child_value in value:
            _nested_secrets(child_value, key, secrets)
    elif isinstance(value, str) and SECRET_NAME.search(key) and len(value) >= 4:
        secrets.add(value)


def _secret_values(environment: Mapping[str, str]) -> list[str]:
    secrets = set()
    for name, value in environment.items():
        if not value or not SECRET_NAME.search(name):
            continue
        if len(value) >= 4:
            secrets.add(value)
        try:
            _nested_secrets(json.loads(value), name, secrets)
        except json.JSONDecodeError:
            pass
    return sorted(secrets, key=len, reverse=True)


def scrub_evidence(paths: Sequence[str | Path], environment: Mapping[str, str] | None = None) -> None:
    secrets = _secret_values(environment or os.environ)
    files = []
    for item in paths:
        path = Path(item)
        if path.is_symlink():
            continue
        if path.is_dir():
            files.extend(child for child in path.iterdir() if child.is_file() and not child.is_symlink())
        elif path.is_file():
            files.append(path)
    for path in files:
        content = path.read_text(encoding="utf-8", errors="replace")
        for secret in secrets:
            content = content.replace(secret, "[REDACTED]")
        path.write_text(content, encoding="utf-8")


def main() -> int:
    scrub_evidence(sys.argv[1:])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
