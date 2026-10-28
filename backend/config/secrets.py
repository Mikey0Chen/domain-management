"""Secret access for configuration.

File-backed secrets are the only implemented provider. Company KMS or Vault integration is a
later facility: an unsupported provider name is refused loudly instead of falling back to
files, so a wrong setting can never silently downgrade secret handling.
"""

import os
import stat
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

SUPPORTED_PROVIDERS = {"file"}
UNIMPLEMENTED_PROVIDERS = {"kms", "aliyun-kms", "vault", "secretmanager", "aws-secrets-manager"}
MAX_SECRET_BYTES = 4096
# Write and execute bits are refused for everyone. Read access must stay available to the
# container's unprivileged user: Compose file mounts and Compose secrets both keep the host
# owner and are readable by other, so the host directory permissions (0700, outside the
# repository) are what actually restricts who can read the file.
FORBIDDEN_MODE_BITS = 0o222 | 0o111


def provider_name(environ=None):
    value = (environ or os.environ).get("SECRET_PROVIDER", "file")
    return str(value).strip().lower() or "file"


def get_provider(environ=None):
    name = provider_name(environ)
    if name in UNIMPLEMENTED_PROVIDERS:
        raise ImproperlyConfigured(
            f"SECRET_PROVIDER={name} 尚未实现：需要公司密钥管理设施接入后才可用，当前仅支持 file。"
        )
    if name not in SUPPORTED_PROVIDERS:
        raise ImproperlyConfigured(f"SECRET_PROVIDER 取值不受支持：{name}。")
    return FileProvider(environ or os.environ)


def secret_path(environ, name):
    filename = str(environ.get(f"{name}_FILE", "")).strip()
    return Path(filename) if filename else None


def file_violations(path, name):
    """Problems that make a secret file unsafe to read; an empty list means acceptable."""
    if path is None:
        return [f"{name}_FILE 未配置"]
    if not path.is_absolute():
        return [f"{name}_FILE 必须是绝对路径"]
    try:
        info = os.stat(path, follow_symlinks=False)
    except OSError:
        return [f"{name}_FILE 不存在或不可读"]
    if stat.S_ISLNK(info.st_mode):
        return [f"{name}_FILE 不能是符号链接"]
    if not stat.S_ISREG(info.st_mode):
        return [f"{name}_FILE 必须是普通文件"]
    if info.st_size > MAX_SECRET_BYTES:
        return [f"{name}_FILE 超过 {MAX_SECRET_BYTES} 字节"]
    mode = stat.S_IMODE(info.st_mode)
    if mode & FORBIDDEN_MODE_BITS:
        return [f"{name}_FILE 权限过宽（{mode:04o}），不允许写或执行位"]
    return []


class FileProvider:
    """Reads secrets from ``<NAME>_FILE`` (preferred) or a plain environment variable."""

    name = "file"

    def __init__(self, environ):
        self.environ = environ

    def read(self, name, *, minimum_length=0):
        path = secret_path(self.environ, name)
        if path is not None:
            return self._read_file(path, name, minimum_length)
        value = str(self.environ.get(name, "")).strip()
        if not value:
            raise ImproperlyConfigured(f"Configure {name}_FILE or {name}.")
        if minimum_length and len(value) < minimum_length:
            raise ImproperlyConfigured(f"{name} must contain at least {minimum_length} characters.")
        return value

    def _read_file(self, path, name, minimum_length):
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            raise ImproperlyConfigured(f"{name}_FILE 无法读取。") from None
        with os.fdopen(descriptor) as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_SECRET_BYTES:
                raise ImproperlyConfigured(f"{name}_FILE 不是受支持的普通文件。")
            value = handle.read().strip()
        if not value:
            raise ImproperlyConfigured(f"{name}_FILE 为空。")
        if minimum_length and len(value) < minimum_length:
            raise ImproperlyConfigured(f"{name} 长度不足 {minimum_length} 个字符。")
        return value
