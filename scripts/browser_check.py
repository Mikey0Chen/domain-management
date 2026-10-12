#!/usr/bin/env python3
"""Run browser checks with private, temporary users against a loopback-only preview."""

import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / ".secrets" / "browser_fixture.json"


def run(args, **kwargs):
    return subprocess.run(args, cwd=ROOT, check=True, **kwargs)


def main():
    config = json.loads(
        run(["docker", "compose", "config", "--format", "json"], stdout=subprocess.PIPE).stdout
    )
    ports = config["services"]["web"]["ports"]
    if len(ports) != 1 or ports[0].get("host_ip") != "127.0.0.1":
        raise SystemExit("Browser fixtures require WEB_BIND=127.0.0.1 in an isolated preview.")
    bindings = (
        run(["docker", "compose", "port", "web", "8080"], stdout=subprocess.PIPE)
        .stdout.decode()
        .strip()
    )
    if bindings != "127.0.0.1:" + str(ports[0]["published"]):
        raise SystemExit("Running service binding does not match the loopback configuration.")
    if FIXTURE.exists():
        raise SystemExit("A fixture credential file already exists; review cleanup first.")
    commands = (ROOT / "scripts" / "browser_fixtures.py").read_bytes()
    create = [
        "docker",
        "compose",
        "exec",
        "-T",
        "-e",
        "APP_ENV=test",
        "api",
        "python",
        "manage.py",
        "shell",
    ]
    run(create, input=commands)
    try:
        fd = os.open(str(FIXTURE), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            # Docker archive/cp cannot reliably read files on container tmpfs mounts.
            run(
                [
                    "docker",
                    "compose",
                    "exec",
                    "-T",
                    "api",
                    "cat",
                    "/tmp/domain_browser_fixtures.json",
                ],
                stdout=handle,
            )
        env = dict(os.environ)
        env["PLAYWRIGHT_BASE_URL"] = "https://" + bindings
        env["E2E_ALLOW_SELF_SIGNED"] = "true"
        env["E2E_CREDENTIALS_FILE"] = str(FIXTURE)
        subprocess.run(["npm", "run", "test:e2e"], cwd=ROOT / "frontend", env=env, check=True)
    finally:
        cleanup = [
            "docker",
            "compose",
            "exec",
            "-T",
            "-e",
            "APP_ENV=test",
            "-e",
            "FIXTURE_ACTION=delete",
            "api",
            "python",
            "manage.py",
            "shell",
        ]
        run(cleanup, input=commands)
        if FIXTURE.is_file():
            FIXTURE.unlink()


if __name__ == "__main__":
    main()
