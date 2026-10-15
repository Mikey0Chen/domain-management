#!/usr/bin/env python3
"""Initialize local-only configuration. Compatible with Python 3.6+."""

import os
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def write_once(path, content, mode):
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    except FileExistsError:
        if path.is_symlink() or not path.is_file():
            raise RuntimeError("Refusing unsafe existing path: " + str(path)) from None
        return
    with os.fdopen(fd, "w") as handle:
        handle.write(content)


def main():
    directory = ROOT / ".secrets"
    if directory.is_symlink():
        raise RuntimeError("Secret directory must not be a symlink.")
    directory.mkdir(mode=0o700, exist_ok=True)
    directory.chmod(0o700)
    for name in ["cloud_accounts", "notify_channels"]:
        mount = directory / name
        if mount.is_symlink():
            raise RuntimeError("Credential directory must not be a symlink: " + name)
        mount.mkdir(mode=0o755, exist_ok=True)
        mount.chmod(0o755)
    # The host directory is owner-only; individual read-only mounts must be readable by
    # the non-root application UID. Compose local file mounts cannot remap ownership.
    for name in ["django_secret_key", "db_password"]:
        write_once(directory / name, secrets.token_urlsafe(64) + "\n", 0o444)
    write_once(ROOT / ".env", (ROOT / ".env.example").read_text(), 0o600)
    print("Development configuration initialized. Existing files preserved; no secrets printed.")


if __name__ == "__main__":
    main()
