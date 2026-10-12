"""Only QueryDomainList is exposed; SDK credentials never enter API responses or logs."""

import json
import os
import re
import stat
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from django.conf import settings

PAGE_SIZE = 50
MAX_ITEMS = 10000
ERROR_MESSAGES = {
    "credentials_missing": "尚未配置该连接的云凭据。",
    "credentials_invalid": "云凭据文件格式不正确，请联系运维检查。",
    "access_denied": "阿里云拒绝认证或授权，请检查只读身份及有效期。",
    "provider_unavailable": "阿里云请求超时、限流或服务不可用，稍后自动重试。",
    "provider_rejected": "阿里云拒绝请求，请按任务编号检查接口配置。",
    "invalid_snapshot": "分页数据不完整或字段异常，已保留上次成功数据。",
    "sync_deadline": "同步超时，已保留上次成功数据。",
    "worker_interrupted": "同步进程中断，将重新安排同步。",
    "internal_error": "同步暂时失败，请按任务编号联系管理员。",
}


class SyncError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(ERROR_MESSAGES[code])


@dataclass(frozen=True)
class Observation:
    name: str
    instance_id: str
    expires_on: object
    registered_on: object
    auto_renew: bool | None
    domain_status: str


def read_credentials(slug):
    if not re.fullmatch(r"[a-z0-9-]{1,40}", slug):
        raise SyncError("credentials_invalid")
    filename = Path(settings.CLOUD_CREDENTIALS_DIR) / (slug + ".json")
    try:
        fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd) as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > 16384:
                raise SyncError("credentials_invalid")
            data = json.load(handle)
        if not isinstance(data, dict) or set(data) - {
            "access_key_id",
            "access_key_secret",
            "security_token",
        }:
            raise SyncError("credentials_invalid")
        for key in ("access_key_id", "access_key_secret"):
            if not isinstance(data.get(key), str) or not 1 <= len(data[key]) <= 512:
                raise SyncError("credentials_invalid")
        if "security_token" in data and (
            not isinstance(data["security_token"], str) or not data["security_token"]
        ):
            raise SyncError("credentials_invalid")
        return data
    except FileNotFoundError:
        raise SyncError("credentials_missing") from None
    except (OSError, ValueError, UnicodeError):
        raise SyncError("credentials_invalid") from None


def date_from_millis(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value < 4102444800000:
        raise SyncError("invalid_snapshot")
    return datetime.fromtimestamp(value / 1000, UTC).astimezone(ZoneInfo("Asia/Shanghai")).date()


def observation(data):
    try:
        if not isinstance(data, dict):
            raise ValueError
        name = data["DomainName"].encode("idna").decode("ascii").lower().rstrip(".")
        if (
            len(name) > 253
            or "." not in name
            or any(
                not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in name.split(".")
            )
        ):
            raise ValueError
        auto = data.get("AutoRenewEnabled")
        if auto is not None and type(auto) is not bool:
            raise ValueError
        instance = data.get("InstanceId") or ""
        status = str(data.get("DomainStatus") or "")
        if not isinstance(instance, str) or len(instance) > 128 or len(status) > 40:
            raise ValueError
        return Observation(
            name,
            instance,
            date_from_millis(data.get("ExpirationDateLong")),
            date_from_millis(data.get("RegistrationDateLong")),
            auto,
            status,
        )
    except (KeyError, ValueError, AttributeError, UnicodeError):
        raise SyncError("invalid_snapshot") from None


class AliyunDomains:
    def __init__(self, slug):
        from alibabacloud_domain20180129.client import Client
        from alibabacloud_tea_openapi.utils_models import Config

        credentials = read_credentials(slug)
        self.client = Client(
            Config(
                access_key_id=credentials["access_key_id"],
                access_key_secret=credentials["access_key_secret"],
                security_token=credentials.get("security_token"),
                type="sts" if credentials.get("security_token") else "access_key",
                region_id="cn-hangzhou",
                endpoint="domain.aliyuncs.com",
                protocol="https",
            )
        )

    def page(self, number, pulse):
        from alibabacloud_domain20180129.models import QueryDomainListRequest
        from darabonba.runtime import RuntimeOptions

        for attempt in range(3):
            pulse()
            try:
                response = self.client.query_domain_list_with_options(
                    QueryDomainListRequest(
                        page_num=number,
                        page_size=PAGE_SIZE,
                        order_key_type="RegistrationDate",
                        order_by_type="ASC",
                    ),
                    RuntimeOptions(
                        connect_timeout=5000, read_timeout=10000, autoretry=False, ignore_ssl=False
                    ),
                )
                return response.body.to_map()
            except Exception as error:
                code = str(getattr(error, "code", ""))
                status = getattr(error, "status_code", None)
                if code.startswith(
                    (
                        "InvalidAccessKeyId",
                        "SignatureDoesNotMatch",
                        "Forbidden",
                        "InvalidSecurityToken",
                        "SecurityTokenExpired",
                    )
                ):
                    raise SyncError("access_denied") from None
                transient = status in {429, 500, 502, 503, 504} or code.startswith(
                    ("Throttling", "ServiceUnavailable")
                )
                transient = transient or type(error).__name__ in {
                    "Timeout",
                    "ConnectTimeout",
                    "ReadTimeout",
                    "ConnectionError",
                    "UnretryableException",
                    "RequestError",
                }
                if not transient or attempt == 2:
                    raise SyncError(
                        "provider_unavailable" if transient else "provider_rejected"
                    ) from None
                time.sleep(2**attempt)
        raise SyncError("provider_unavailable")


def snapshot(provider, pulse, progress):
    found = {}
    expected = None
    request_ids = []
    for number in range(1, MAX_ITEMS // PAGE_SIZE + 2):
        body = provider.page(number, pulse)
        if not isinstance(body, dict):
            raise SyncError("invalid_snapshot")
        total = body.get("TotalItemNum")
        more = body.get("NextPage")
        data = body.get("Data")
        rows = data.get("Domain") if isinstance(data, dict) else None
        if (
            type(total) is not int
            or not 0 <= total <= MAX_ITEMS
            or type(more) is not bool
            or not isinstance(rows, list)
        ):
            raise SyncError("invalid_snapshot")
        if expected is not None and total != expected:
            raise SyncError("invalid_snapshot")
        expected = total
        if len(rows) > PAGE_SIZE or (more and not rows):
            raise SyncError("invalid_snapshot")
        for row in rows:
            item = observation(row)
            if item.name in found:
                raise SyncError("invalid_snapshot")
            found[item.name] = item
        if len(found) > expected:
            raise SyncError("invalid_snapshot")
        try:
            request_ids.append(str(uuid.UUID(body["RequestId"])))
        except (KeyError, ValueError, TypeError, AttributeError):
            raise SyncError("invalid_snapshot") from None
        progress(number, len(found), request_ids)
        if not more:
            if len(found) != expected:
                raise SyncError("invalid_snapshot")
            return list(found.values())
    raise SyncError("invalid_snapshot")
