#!/usr/bin/env python3
"""Collect SMTP settings for expiry notifications on an authorized server terminal."""

import argparse
import getpass
import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOST_PATTERN = re.compile(r"^[A-Za-z0-9.-]{1,253}$")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--replace", action="store_true", help="Replace an existing SMTP file.")
    args = parser.parse_args()
    if not sys.stdin.isatty():
        raise SystemExit(
            "Use an interactive terminal so the SMTP password can be entered without echo."
        )
    directory = ROOT / ".secrets" / "notify_channels"
    if (ROOT / ".secrets").is_symlink() or directory.is_symlink() or not directory.is_dir():
        raise SystemExit("Run init_dev.py first; channel directories must not be symlinks.")
    path = directory / "smtp.json"
    if path.is_symlink() or (path.exists() and not args.replace):
        raise SystemExit("Existing file preserved. Use --replace only for an intended rotation.")
    host = input("SMTP 服务器地址: ").strip()
    port = input("端口（465 为 SSL，587 为 STARTTLS）: ").strip()
    security = input("加密方式（ssl/starttls）: ").strip().lower()
    sender = input("发件人地址: ").strip()
    username = input("登录用户名（服务器不要求认证时直接回车）: ").strip()
    password = getpass.getpass("密码或授权码（不回显）: ") if username else ""
    if (
        not HOST_PATTERN.fullmatch(host)
        or not port.isdigit()
        or not 1 <= int(port) <= 65535
        or security not in {"ssl", "starttls"}
        or "@" not in sender
        or not 3 <= len(sender) <= 254
        or any(character.isspace() for character in sender)
        or len(username) > 320
        or (username and not 1 <= len(password) <= 512)
    ):
        raise SystemExit("Invalid SMTP settings; nothing was saved.")
    data = {
        "host": host,
        "port": int(port),
        "username": username,
        "password": password,
        "sender": sender,
        "security": security,
    }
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
        print("SMTP settings saved privately. No password printed.")
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


if __name__ == "__main__":
    main()
