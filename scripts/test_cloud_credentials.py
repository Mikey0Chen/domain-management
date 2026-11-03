import contextlib
import io
import json
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import configure_cloud_credentials


class CredentialSetupTests(unittest.TestCase):
    def test_private_file_and_no_terminal_echo_or_implicit_overwrite(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            directory = root / ".secrets" / "cloud_accounts"
            directory.mkdir(parents=True)
            key, token = secrets.token_urlsafe(24), secrets.token_urlsafe(32)
            output = io.StringIO()
            with (
                patch.object(configure_cloud_credentials, "ROOT", root),
                patch("sys.argv", ["configure_cloud_credentials.py", "test"]),
                patch("sys.stdin.isatty", return_value=True),
                patch("getpass.getpass", side_effect=[key, key, token]),
                contextlib.redirect_stdout(output),
            ):
                configure_cloud_credentials.main()
                with self.assertRaises(SystemExit):
                    configure_cloud_credentials.main()
            path = directory / "test.json"
            self.assertEqual(path.stat().st_mode & 0o777, 0o444)
            data = json.loads(path.read_text())
            self.assertTrue(data["access_key_secret"] == key)
            self.assertTrue(data["security_token"] == token)
            self.assertNotIn(key, output.getvalue())
            self.assertEqual(len(list(directory.iterdir())), 1)

    def test_redirected_input_is_rejected_before_credentials_are_read(self):
        with (
            patch("sys.argv", ["configure_cloud_credentials.py", "test"]),
            patch("sys.stdin.isatty", return_value=False),
            patch("getpass.getpass") as prompt,
        ):
            with self.assertRaises(SystemExit):
                configure_cloud_credentials.main()
            prompt.assert_not_called()

    def test_tencent_provider_writes_its_own_key_names(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            directory = root / ".secrets" / "cloud_accounts"
            directory.mkdir(parents=True)
            key, token = secrets.token_urlsafe(24), secrets.token_urlsafe(32)
            output = io.StringIO()
            with (
                patch.object(configure_cloud_credentials, "ROOT", root),
                patch(
                    "sys.argv",
                    ["configure_cloud_credentials.py", "tc", "--provider", "tencent"],
                ),
                patch("sys.stdin.isatty", return_value=True),
                patch("getpass.getpass", side_effect=["AKID" + key, key, token]),
                contextlib.redirect_stdout(output),
            ):
                configure_cloud_credentials.main()
            data = json.loads((directory / "tc.json").read_text())
            self.assertEqual(set(data), {"secret_id", "secret_key", "token"})
            self.assertEqual((data["secret_key"], data["token"]), (key, token))
            self.assertNotIn(key, output.getvalue())
