"""Production startup guardrails.

The checks are pure functions over the environment so they can be unit tested directly, and
the production branch refuses to boot while any of them fails. Development and test defaults
are unchanged.
"""

import re
from urllib.parse import urlsplit

from .secrets import file_violations, secret_path

AUDIT_SINKS = {"none", "http", "syslog"}
HOSTNAME = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\.?$"
)
HOST_PORT = re.compile(r"^[A-Za-z0-9.-]{1,253}:[0-9]{1,5}$")
# Secrets that must always arrive as files in production; environment variables may leak into
# process listings, container inspection output and crash reports.
FILE_BACKED_SECRETS = ("DJANGO_SECRET_KEY", "DB_PASSWORD")


def truthy(value):
    return str(value).strip().lower() == "true"


def positive_int(value, default):
    """Parse a positive integer setting; anything else falls back to the default."""
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default


def entries(value):
    if value is None:
        return []
    return [item.strip() for item in str(value).split(",") if item.strip()]


def _host_problem(host):
    if host == "*":
        return "DJANGO_ALLOWED_HOSTS 不允许通配 *"
    if not HOSTNAME.match(host):
        return f"DJANGO_ALLOWED_HOSTS 含无效主机名：{host}"
    return ""


def production_violations(environ):
    """Every way the supplied production environment is unsafe to start with."""
    problems = []
    if not truthy(environ.get("HTTPS_ENABLED", "")):
        problems.append("HTTPS_ENABLED 必须为 true")
    hosts = entries(environ.get("DJANGO_ALLOWED_HOSTS", ""))
    if not hosts:
        problems.append("DJANGO_ALLOWED_HOSTS 必须显式列出访问域名或地址")
    for host in hosts:
        problem = _host_problem(host)
        if problem:
            problems.append(problem)
    origins = entries(environ.get("CSRF_TRUSTED_ORIGINS", ""))
    if not origins:
        problems.append("CSRF_TRUSTED_ORIGINS 必须显式列出 https 来源")
    for origin in origins:
        parsed = urlsplit(origin)
        if parsed.scheme != "https" or not parsed.hostname or parsed.hostname == "*":
            problems.append(f"CSRF_TRUSTED_ORIGINS 只接受明确的 https 来源：{origin}")
    if truthy(environ.get("ENABLE_DEMO", "")):
        problems.append("生产环境不允许开启 ENABLE_DEMO")
    for flag, directory in (
        ("ENABLE_CLOUD_SYNC", "CLOUD_CREDENTIALS_DIR"),
        ("ENABLE_NOTIFICATIONS", "NOTIFY_CREDENTIALS_DIR"),
    ):
        if truthy(environ.get(flag, "")) and not str(environ.get(directory, "")).strip():
            problems.append(f"开启 {flag} 时必须显式配置 {directory}")
    problems.extend(_audit_sink_violations(environ))
    if (
        truthy(environ.get("AUDIT_REQUIRE_SINK", ""))
        and (str(environ.get("AUDIT_SINK", "none")).strip().lower() or "none") == "none"
    ):
        problems.append("AUDIT_REQUIRE_SINK=true 时必须配置 AUDIT_SINK")
    recipients = entries(environ.get("ALERT_RECIPIENTS", ""))
    if not recipients:
        problems.append("ALERT_RECIPIENTS 必须配置告警值守收件人")
    for recipient in recipients:
        if (
            "@" not in recipient
            or any(character.isspace() for character in recipient)
            or len(recipient) > 254
        ):
            problems.append(f"ALERT_RECIPIENTS 含无效地址：{recipient}")
    return problems


def _audit_sink_violations(environ):
    sink = str(environ.get("AUDIT_SINK", "none")).strip().lower() or "none"
    if sink not in AUDIT_SINKS:
        return ["AUDIT_SINK 只接受 none／http／syslog"]
    if sink == "http":
        parsed = urlsplit(str(environ.get("AUDIT_SINK_URL", "")).strip())
        if parsed.scheme != "https" or not parsed.hostname:
            return ["AUDIT_SINK=http 时必须提供 https 形式的 AUDIT_SINK_URL"]
    if sink == "syslog" and not HOST_PORT.match(str(environ.get("AUDIT_SINK_ADDRESS", "")).strip()):
        return ["AUDIT_SINK=syslog 时必须提供 主机:端口 形式的 AUDIT_SINK_ADDRESS"]
    return []


def required_secret_files(environ):
    """Secrets that production loads from files, with their configured paths."""
    return {name: secret_path(environ, name) for name in FILE_BACKED_SECRETS}


def production_problems(environ):
    """Environment problems plus unsafe secret files; drives the startup refusal."""
    problems = production_violations(environ)
    for name, path in required_secret_files(environ).items():
        problems.extend(file_violations(path, name))
    return problems
