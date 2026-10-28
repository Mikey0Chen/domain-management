"""Startup guardrail and secret provider tests.

These cover the production refusal path directly as pure functions; booting a real container
with a broken environment is covered by the isolated deployment checks in the phase report.
"""

import os
import tempfile
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

from config.secrets import FileProvider, file_violations, get_provider, provider_name, secret_path
from config.startup import (
    entries,
    positive_int,
    production_problems,
    production_violations,
    required_secret_files,
    truthy,
)

VALID_PRODUCTION = {
    "APP_ENV": "production",
    "HTTPS_ENABLED": "true",
    "DJANGO_ALLOWED_HOSTS": "domain.example.internal,10.0.0.5",
    "CSRF_TRUSTED_ORIGINS": "https://domain.example.internal",
    "ENABLE_DEMO": "false",
    "ALERT_RECIPIENTS": "ops-oncall@example.internal",
}


def production(**overrides):
    environ = dict(VALID_PRODUCTION)
    environ.update(overrides)
    return environ


class SecretProviderTests(SimpleTestCase):
    def test_default_provider_is_file(self):
        self.assertEqual(provider_name({}), "file")
        self.assertEqual(provider_name({"SECRET_PROVIDER": " FILE "}), "file")
        self.assertIsInstance(get_provider({}), FileProvider)

    def test_unimplemented_providers_are_refused_not_silently_downgraded(self):
        for name in ["kms", "aliyun-kms", "vault", "secretmanager", "aws-secrets-manager"]:
            with self.assertRaises(ImproperlyConfigured) as caught:
                get_provider({"SECRET_PROVIDER": name})
            self.assertIn("尚未实现", str(caught.exception))

    def test_unknown_provider_is_refused(self):
        with self.assertRaises(ImproperlyConfigured) as caught:
            get_provider({"SECRET_PROVIDER": "environment"})
        self.assertIn("取值不受支持", str(caught.exception))

    def test_environment_variable_still_works_for_development(self):
        self.assertEqual(FileProvider({"DB_PASSWORD": "  abc  "}).read("DB_PASSWORD"), "abc")

    def test_missing_and_short_secrets_are_refused(self):
        with self.assertRaises(ImproperlyConfigured):
            FileProvider({}).read("DB_PASSWORD")
        with self.assertRaises(ImproperlyConfigured):
            FileProvider({"DB_PASSWORD": "short"}).read("DB_PASSWORD", minimum_length=50)

    def test_file_secret_is_read_and_trimmed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "secret"
            path.write_text("value-from-file\n")
            self.assertEqual(
                FileProvider({"DB_PASSWORD_FILE": str(path)}).read("DB_PASSWORD"), "value-from-file"
            )

    def test_symlink_secret_file_is_refused_even_when_it_resolves(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "real"
            target.write_text("value")
            link = Path(directory) / "link"
            link.symlink_to(target)
            self.assertEqual(
                file_violations(link, "DB_PASSWORD"), ["DB_PASSWORD_FILE 不能是符号链接"]
            )
            with self.assertRaises(ImproperlyConfigured):
                FileProvider({"DB_PASSWORD_FILE": str(link)}).read("DB_PASSWORD")

    def test_oversized_and_empty_secret_files_are_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            big = Path(directory) / "big"
            big.write_text("x" * 5000)
            self.assertIn("超过 4096 字节", file_violations(big, "DB_PASSWORD")[0])
            empty = Path(directory) / "empty"
            empty.write_text("")
            with self.assertRaises(ImproperlyConfigured):
                FileProvider({"DB_PASSWORD_FILE": str(empty)}).read("DB_PASSWORD")

    def test_missing_directory_and_relative_paths_are_reported(self):
        self.assertEqual(
            file_violations(Path("/nonexistent/secret"), "DB_PASSWORD"),
            ["DB_PASSWORD_FILE 不存在或不可读"],
        )
        self.assertEqual(
            file_violations(Path("relative"), "DB_PASSWORD"),
            ["DB_PASSWORD_FILE 必须是绝对路径"],
        )
        self.assertEqual(file_violations(None, "DB_PASSWORD"), ["DB_PASSWORD_FILE 未配置"])
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(
                file_violations(Path(directory), "DB_PASSWORD"),
                ["DB_PASSWORD_FILE 必须是普通文件"],
            )

    def test_secret_file_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "secret"
            path.write_text("value")
            # Read bits are required for the container's unprivileged user; write and execute
            # bits are refused everywhere.
            for mode in (0o400, 0o440, 0o444, 0o404):
                path.chmod(mode)
                self.assertEqual(file_violations(path, "DB_PASSWORD"), [], mode)
            for mode in (0o600, 0o640, 0o644, 0o664, 0o666, 0o700, 0o777, 0o444 | 0o010):
                path.chmod(mode)
                self.assertEqual(len(file_violations(path, "DB_PASSWORD")), 1, mode)

    def test_secret_path_requires_an_absolute_file_setting(self):
        self.assertIsNone(secret_path({}, "DB_PASSWORD"))
        self.assertEqual(
            secret_path({"DB_PASSWORD_FILE": "/run/secrets/db"}, "DB_PASSWORD"),
            Path("/run/secrets/db"),
        )


class StartupHelpersTests(SimpleTestCase):
    def test_truthy_and_entries_are_strict(self):
        self.assertTrue(truthy(" TRUE "))
        self.assertFalse(truthy("true1"))
        self.assertFalse(truthy(None))
        self.assertEqual(entries(" a , ,b "), ["a", "b"])
        self.assertEqual(entries(None), [])
        self.assertEqual(entries(""), [])

    def test_positive_int(self):
        self.assertEqual(positive_int(" 12 ", 5), 12)
        self.assertEqual(positive_int("0", 5), 5)
        self.assertEqual(positive_int("-3", 5), 5)
        self.assertEqual(positive_int("abc", 5), 5)
        self.assertEqual(positive_int(None, 5), 5)

    def test_alert_recipients_are_required_and_validated(self):
        self.assertTrue(
            any(
                "ALERT_RECIPIENTS" in item
                for item in production_violations(production(ALERT_RECIPIENTS=""))
            )
        )
        self.assertTrue(
            any(
                "无效地址" in item
                for item in production_violations(production(ALERT_RECIPIENTS="not-an-address"))
            )
        )
        self.assertEqual(
            production_violations(
                production(ALERT_RECIPIENTS="a@example.internal, b@example.internal")
            ),
            [],
        )

    def test_audit_require_sink_needs_a_configured_sink(self):
        self.assertTrue(
            any(
                "AUDIT_REQUIRE_SINK" in item
                for item in production_violations(production(AUDIT_REQUIRE_SINK="true"))
            )
        )
        self.assertEqual(
            production_violations(
                production(
                    AUDIT_REQUIRE_SINK="true",
                    AUDIT_SINK="syslog",
                    AUDIT_SINK_ADDRESS="logs.example.internal:6514",
                )
            ),
            [],
        )

    def test_valid_production_environment_has_no_violations(self):
        self.assertEqual(production_violations(production()), [])

    def test_https_and_hosts_are_required(self):
        self.assertTrue(
            any(
                "HTTPS_ENABLED" in item
                for item in production_violations(production(HTTPS_ENABLED="false"))
            )
        )
        self.assertTrue(
            any(
                "DJANGO_ALLOWED_HOSTS" in item
                for item in production_violations(production(DJANGO_ALLOWED_HOSTS=""))
            )
        )
        self.assertTrue(
            any(
                "通配" in item
                for item in production_violations(production(DJANGO_ALLOWED_HOSTS="*"))
            )
        )
        self.assertTrue(
            any(
                "无效主机名" in item
                for item in production_violations(production(DJANGO_ALLOWED_HOSTS="bad host"))
            )
        )

    def test_csrf_origins_must_be_explicit_https(self):
        for value in ["", "http://domain.example.internal", "https://*", "domain.example.internal"]:
            self.assertTrue(
                any(
                    "CSRF_TRUSTED_ORIGINS" in item
                    for item in production_violations(production(CSRF_TRUSTED_ORIGINS=value))
                ),
                value,
            )

    def test_demo_and_directories_are_enforced(self):
        self.assertTrue(
            any(
                "ENABLE_DEMO" in item
                for item in production_violations(production(ENABLE_DEMO="true"))
            )
        )
        self.assertTrue(
            any(
                "CLOUD_CREDENTIALS_DIR" in item
                for item in production_violations(production(ENABLE_CLOUD_SYNC="true"))
            )
        )
        self.assertEqual(
            production_violations(
                production(ENABLE_CLOUD_SYNC="true", CLOUD_CREDENTIALS_DIR="/run/cloud_credentials")
            ),
            [],
        )

    def test_audit_sink_configuration_is_validated(self):
        self.assertTrue(
            any(
                "AUDIT_SINK" in item
                for item in production_violations(production(AUDIT_SINK="kafka"))
            )
        )
        self.assertTrue(
            any(
                "AUDIT_SINK_URL" in item
                for item in production_violations(production(AUDIT_SINK="http"))
            )
        )
        self.assertTrue(
            any(
                "AUDIT_SINK_URL" in item
                for item in production_violations(
                    production(AUDIT_SINK="http", AUDIT_SINK_URL="http://logs")
                )
            )
        )
        self.assertEqual(
            production_violations(
                production(AUDIT_SINK="http", AUDIT_SINK_URL="https://logs.example.internal/audit")
            ),
            [],
        )
        self.assertTrue(
            any(
                "AUDIT_SINK_ADDRESS" in item
                for item in production_violations(production(AUDIT_SINK="syslog"))
            )
        )
        self.assertEqual(
            production_violations(
                production(AUDIT_SINK="syslog", AUDIT_SINK_ADDRESS="logs.example.internal:6514")
            ),
            [],
        )

    def test_required_secret_files_are_named(self):
        self.assertEqual(set(required_secret_files({})), {"DJANGO_SECRET_KEY", "DB_PASSWORD"})

    def test_production_problems_include_unsafe_secret_files(self):
        with tempfile.TemporaryDirectory() as directory:
            secret = Path(directory) / "secret"
            secret.write_text("x" * 60)
            secret.chmod(0o444)
            environ = production(DJANGO_SECRET_KEY_FILE=str(secret), DB_PASSWORD_FILE=str(secret))
            self.assertEqual(production_problems(environ), [])
            secret.chmod(0o644)
            problems = production_problems(environ)
            self.assertEqual(len(problems), 2)
            self.assertTrue(all("权限过宽" in item for item in problems))

    def test_missing_secret_files_are_reported_once_each(self):
        problems = production_problems(production())
        self.assertEqual(len(problems), 2)
        self.assertTrue(all("未配置" in item for item in problems))


class SettingsModuleTests(SimpleTestCase):
    """The shipped settings module must import cleanly in the current environment."""

    def test_current_environment_is_not_production(self):
        from django.conf import settings

        self.assertIn(settings.APP_ENV, {"development", "test"})
        self.assertFalse(settings.IS_PRODUCTION)

    def test_secret_key_came_from_a_file_with_restrictive_permissions(self):
        from django.conf import settings

        path = secret_path(os.environ, "DJANGO_SECRET_KEY")
        self.assertIsNotNone(path)
        self.assertEqual(file_violations(path, "DJANGO_SECRET_KEY"), [])
        self.assertGreaterEqual(len(settings.SECRET_KEY), 50)
