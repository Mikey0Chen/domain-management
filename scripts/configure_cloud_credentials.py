#!/usr/bin/env python3
"""Collect a dedicated read-only cloud identity on an authorized server terminal."""

import argparse
import getpass
import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("slug")
    parser.add_argument(
        "--replace", action="store_true", help="Replace an existing credential file."
    )
    args = parser.parse_args()
    if not sys.stdin.isatty():
        raise SystemExit(
            "Use an interactive terminal so cloud credentials can be entered without echo."
        )
    if not re.fullmatch(r"[a-z0-9-]{1,40}", args.slug):
        raise SystemExit("Invalid connection slug.")
    directory = ROOT / ".secrets" / "cloud_accounts"
    if (ROOT / ".secrets").is_symlink() or directory.is_symlink() or not directory.is_dir():
        raise SystemExit("Run init_dev.py first; credential directories must not be symlinks.")
    path = directory / (args.slug + ".json")
    if path.is_symlink() or (path.exists() and not args.replace):
        raise SystemExit("Existing file preserved. Use --replace only for an intended rotation.")
    data = {
        "access_key_id": getpass.getpass("AccessKey ID（不回显）: "),
        "access_key_secret": getpass.getpass("AccessKey Secret（不回显）: "),
    }
    token = getpass.getpass("STS SecurityToken（使用临时身份时填写，否则直接回车）: ")
    if token:
        data["security_token"] = token
    if (
        any(
            not 1 <= len(data[key]) <= 512 or any(c.isspace() for c in data[key])
            for key in ("access_key_id", "access_key_secret")
        )
        or len(token) > 12000
    ):
        raise SystemExit("Invalid credential length or whitespace; nothing was saved.")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=str(directory), delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(data, handle)
        # Parent .secrets is 0700; the mounted worker directory must allow its non-root UID.
        temporary.chmod(0o444)
        if args.replace:
            os.replace(str(temporary), str(path))
        else:
            os.link(str(temporary), str(path))
        print("Credential file saved privately. No credential values printed.")
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


if __name__ == "__main__":
    main()
