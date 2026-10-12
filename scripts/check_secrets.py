#!/usr/bin/env python3
"""Initial source-only checks. Not a substitute for a full secret-scanning service."""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PATTERNS = [
    ("private-key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("aliyun-access-key", re.compile(r"\bLTAI[A-Za-z0-9]{16,}\b")),
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    ("credential-in-url", re.compile(r"https?://[^\s/:]+:[^\s/@]+@")),
    (
        "literal-credential",
        re.compile(
            r"(?im)^\s*(?:DJANGO_SECRET_KEY|DB_PASSWORD|ACCESS_KEY_SECRET)\s*=\s*"
            r"[\"']?[A-Za-z0-9_+/=-]{16,}[\"']?\s*$"
        ),
    ),
]


def main():
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=ROOT,
        check=True,
        stdout=subprocess.PIPE,
    )
    failures = []
    for filename in set(result.stdout.decode().split("\0")) - {""}:
        path = ROOT / filename
        if path.is_symlink():
            failures.append((filename, "source-symlink-needs-review"))
            continue
        if (
            (path.name.startswith(".env") and path.name != ".env.example")
            or path.suffix in {".pem", ".key", ".p12"}
            or ".secrets" in path.parts
        ):
            failures.append((filename, "forbidden-file"))
            continue
        if not path.is_file():
            continue
        try:
            content = path.read_text()
        except UnicodeDecodeError:
            continue
        for name, pattern in PATTERNS:
            if pattern.search(content):
                failures.append((filename, name))
    for filename, rule in failures:
        print(f"Review required: {filename} [{rule}]")
    if failures:
        raise SystemExit(1)
    print("Basic source secret checks passed. No credential values printed.")


if __name__ == "__main__":
    main()
