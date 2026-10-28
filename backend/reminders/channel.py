"""SMTP delivery. The credential file is mounted on the worker only and never echoed."""

import contextlib
import json
import os
import smtplib
import ssl
import stat
from email.message import EmailMessage
from pathlib import Path

from django.conf import settings

ERROR_MESSAGES = {
    "channel_unconfigured": "尚未配置邮件渠道，请由运维在 worker 上配置 SMTP。",
    "channel_invalid": "邮件渠道配置格式不正确，请联系运维检查。",
    "channel_unreachable": "无法连接邮件服务器，稍后自动重试。",
    "channel_tls_failed": "邮件服务器 TLS 校验失败，请检查证书与加密方式。",
    "channel_auth_failed": "邮件服务器拒绝认证，请检查账号或授权码。",
    "channel_rejected": "邮件服务器拒绝发件人或收件人，请检查地址配置。",
    "channel_disabled": "通知开关未启用，未发送。",
    "worker_interrupted": "发送进程中断，请确认后重试。",
}
REQUIRED_FIELDS = {"host", "port", "username", "password", "sender", "security"}
TIMEOUT_SECONDS = 10


class ChannelError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(ERROR_MESSAGES[code])


def credentials_path():
    return Path(settings.NOTIFY_CREDENTIALS_DIR) / "smtp.json"


def channel_configured():
    """True when a regular (non-symlink) credential file exists; contents are not read."""
    try:
        info = os.stat(credentials_path(), follow_symlinks=False)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode)


def read_smtp():
    try:
        fd = os.open(credentials_path(), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd) as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > 16384:
                raise ValueError
            data = json.load(handle)
        if not isinstance(data, dict) or set(data) != REQUIRED_FIELDS:
            raise ValueError
        host, port, sender = data["host"], data["port"], data["sender"]
        username, password, security = data["username"], data["password"], data["security"]
        if (
            not isinstance(host, str)
            or not 1 <= len(host) <= 253
            or any(character.isspace() for character in host)
            or isinstance(port, bool)
            or not isinstance(port, int)
            or not 1 <= port <= 65535
            or not isinstance(username, str)
            or len(username) > 320
            or not isinstance(password, str)
            or len(password) > 512
            or (username and not password)
            or not isinstance(sender, str)
            or not 3 <= len(sender) <= 254
            or "@" not in sender
            or any(character.isspace() for character in sender)
            or security not in {"ssl", "starttls"}
        ):
            raise ValueError
        return data
    except FileNotFoundError:
        raise ChannelError("channel_unconfigured") from None
    except (OSError, ValueError, UnicodeError):
        raise ChannelError("channel_invalid") from None


def deliver(task):
    """Send one task. Returns None on success or a stable error code; never raises."""
    return send(task.recipients, task.subject, task.body)


def send(recipients, subject, body):
    """Send one plain-text message. Returns None on success or a stable error code; never raises."""
    if not settings.ENABLE_NOTIFICATIONS:
        return "channel_disabled"
    try:
        config = read_smtp()
    except ChannelError as error:
        return error.code
    message = EmailMessage()
    message["From"] = config["sender"]
    message["To"] = ", ".join(recipients)
    message["Subject"] = subject
    message.set_content(body)
    context = ssl.create_default_context()
    try:
        if config["security"] == "ssl":
            server = smtplib.SMTP_SSL(
                config["host"], config["port"], timeout=TIMEOUT_SECONDS, context=context
            )
        else:
            server = smtplib.SMTP(config["host"], config["port"], timeout=TIMEOUT_SECONDS)
            server.starttls(context=context)
        try:
            if config["username"]:
                server.login(config["username"], config["password"])
            refused = server.send_message(message)
        finally:
            # Closing the socket must not hide the delivery outcome.
            with contextlib.suppress(Exception):
                server.quit()
        return "channel_rejected" if refused else None
    except smtplib.SMTPAuthenticationError:
        return "channel_auth_failed"
    except smtplib.SMTPNotSupportedError:
        return "channel_tls_failed"
    except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError):
        return "channel_rejected"
    except ssl.SSLError:
        return "channel_tls_failed"
    except (smtplib.SMTPException, OSError):
        # Transport errors may quote server banners; only the stable code is recorded.
        return "channel_unreachable"
