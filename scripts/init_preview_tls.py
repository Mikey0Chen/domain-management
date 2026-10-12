#!/usr/bin/env python3
"""Generate a local preview certificate; trusted company certificates replace it later."""

import argparse
import ipaddress
import os
import re
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="localhost")
    host = parser.parse_args().host
    try:
        entry = "IP:" + str(ipaddress.ip_address(host))
    except ValueError:
        if not re.fullmatch(r"[a-zA-Z0-9.-]{1,253}", host):
            raise SystemExit("Invalid preview hostname.") from None
        entry = "DNS:" + host
    directory = ROOT / ".secrets"
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink():
        raise SystemExit("Secret directory must not be a symlink.")
    directory.chmod(0o700)
    key, cert = directory / "tls.key", directory / "tls.crt"
    if key.exists() or cert.exists():
        if not (key.is_file() and cert.is_file()) or key.is_symlink() or cert.is_symlink():
            raise SystemExit("Incomplete or unsafe certificate files. Review before continuing.")
        print("Existing preview TLS files preserved.")
        return
    # Supply a complete config so host OpenSSL defaults cannot add duplicate extensions.
    # Some OpenSSL 1.1.1 builds append -addext to the default v3_ca section.
    alt_names = ",".join(sorted({entry, "IP:127.0.0.1", "DNS:localhost", "DNS:web"}))
    config = "\n".join(
        [
            "[req]",
            "prompt = no",
            "distinguished_name = subject",
            "x509_extensions = server_cert",
            "[subject]",
            "CN = Domain Management Preview",
            "[server_cert]",
            "basicConstraints = critical,CA:FALSE",
            "keyUsage = critical,digitalSignature,keyEncipherment",
            "extendedKeyUsage = serverAuth",
            "subjectAltName = " + alt_names,
            "subjectKeyIdentifier = hash",
            "",
        ]
    )
    with tempfile.TemporaryDirectory(prefix="tls-staging-", dir=str(directory)) as staging:
        staged = Path(staging)
        config_file = staged / "openssl.cnf"
        config_file.write_text(config)
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:3072",
                "-sha256",
                "-nodes",
                "-keyout",
                str(staged / "tls.key"),
                "-out",
                str(staged / "tls.crt"),
                "-days",
                "30",
                "-config",
                str(config_file),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        (staged / "tls.key").chmod(0o444)
        (staged / "tls.crt").chmod(0o444)
        os.replace(str(staged / "tls.key"), str(key))
        os.replace(str(staged / "tls.crt"), str(cert))
    key.chmod(0o444)
    cert.chmod(0o444)
    subprocess.run(
        ["openssl", "x509", "-in", str(cert), "-noout", "-fingerprint", "-sha256", "-dates"],
        check=True,
    )
    print("Self-signed preview certificate created. Explicit certificate trust is required.")


if __name__ == "__main__":
    main()
