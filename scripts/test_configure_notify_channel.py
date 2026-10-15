import contextlib
import io
import json
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import configure_notify_channel

ANSWERS = ["smtp.example.com", "465", "ssl", "robot@example.com", "robot"]


class NotifyChannelSetupTests(unittest.TestCase):
    def test_private_file_without_echo_or_implicit_overwrite(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            directory = root / ".secrets" / "notify_channels"
            directory.mkdir(parents=True)
            password = secrets.token_urlsafe(24)
            output = io.StringIO()
            with (
                patch.object(configure_notify_channel, "ROOT", root),
                patch("sys.argv", ["configure_notify_channel.py"]),
                patch("sys.stdin.isatty", return_value=True),
                patch("builtins.input", side_effect=ANSWERS + ANSWERS),
                patch("getpass.getpass", side_effect=[password, password]),
                contextlib.redirect_stdout(output),
            ):
                configure_notify_channel.main()
                with self.assertRaises(SystemExit):
                    configure_notify_channel.main()
            path = directory / "smtp.json"
            self.assertEqual(path.stat().st_mode & 0o777, 0o444)
            data = json.loads(path.read_text())
            self.assertEqual(
                (data["host"], data["port"], data["security"], data["username"]),
                ("smtp.example.com", 465, "ssl", "robot"),
            )
            self.assertTrue(data["password"] == password)
            self.assertNotIn(password, output.getvalue())
            self.assertEqual(len(list(directory.iterdir())), 1)

    def test_redirected_input_and_invalid_settings_are_rejected(self):
        with (
            patch("sys.argv", ["configure_notify_channel.py"]),
            patch("sys.stdin.isatty", return_value=False),
            patch("getpass.getpass") as prompt,
        ):
            with self.assertRaises(SystemExit):
                configure_notify_channel.main()
            prompt.assert_not_called()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            directory = root / ".secrets" / "notify_channels"
            directory.mkdir(parents=True)
            with (
                patch.object(configure_notify_channel, "ROOT", root),
                patch("sys.argv", ["configure_notify_channel.py"]),
                patch("sys.stdin.isatty", return_value=True),
                patch(
                    "builtins.input", side_effect=["smtp.example.com", "70000", "ssl", "a@b.cn", ""]
                ),
                patch("getpass.getpass", return_value=""),
            ):
                with self.assertRaises(SystemExit):
                    configure_notify_channel.main()
            self.assertEqual(list(directory.iterdir()), [])
