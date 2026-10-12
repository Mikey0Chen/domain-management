#!/usr/bin/env python3
"""Create preview administrators and retrieve credentials without terminal output."""

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    path = ROOT / ".secrets" / "initial_access.json"
    if path.exists() or path.is_symlink():
        raise SystemExit("Initial credential file already exists; refusing to overwrite it.")
    subprocess.run(
        [
            "docker",
            "compose",
            "exec",
            "-T",
            "api",
            "python",
            "manage.py",
            "bootstrap_access",
            "--output",
            "/tmp/initial_access.json",
        ],
        cwd=ROOT,
        check=True,
    )
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        subprocess.run(
            ["docker", "compose", "exec", "-T", "api", "cat", "/tmp/initial_access.json"],
            cwd=ROOT,
            check=True,
            stdout=handle,
        )
    subprocess.run(
        [
            "docker",
            "compose",
            "exec",
            "-T",
            "api",
            "python",
            "-c",
            "from pathlib import Path; Path('/tmp/initial_access.json').unlink()",
        ],
        cwd=ROOT,
        check=True,
    )
    print("Private initial credentials saved to .secrets/initial_access.json (mode 0600).")


if __name__ == "__main__":
    main()
