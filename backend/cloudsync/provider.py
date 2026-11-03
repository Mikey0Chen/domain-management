"""Read-only domain inventory clients.

Only listing calls are exposed. Credentials never enter API responses, logs or exception text.
Each vendor client turns its own response shape into vendor-neutral ``Page`` objects, so
``snapshot`` and everything downstream (assets, reminders, renewals) stay vendor-agnostic.
"""

import hashlib
import hmac
import http.client
import json
import os
import re
import ssl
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
    "access_denied": "云厂商拒绝认证或授权，请检查只读身份及有效期。",
    "provider_unavailable": "云厂商请求超时、限流或服务不可用，稍后自动重试。",
    "provider_rejected": "云厂商拒绝请求，请按任务编号检查接口配置。",
    "invalid_snapshot": "分页数据不完整或字段异常，已保留上次成功数据。",
    "sync_deadline": "同步超时，已保留上次成功数据。",
    "worker_interrupted": "同步进程中断，将重新安排同步。",
    "internal_error": "同步暂时失败，请按任务编号联系管理员。",
}
# Required keys and the single optional temporary-credential key, per vendor. The file holds
# nothing else; unknown keys are rejected so a misnamed secret cannot be silently ignored.
CREDENTIAL_KEYS = {
    "aliyun": (("access_key_id", "access_key_secret"), "security_token"),
    "tencent": (("secret_id", "secret_key"), "token"),
}
TRANSIENT_HTTP = {429, 500, 502, 503, 504}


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


@dataclass(frozen=True)
class Page:
    """One page of a vendor listing, already reduced to vendor-neutral observations."""

    rows: list
    total: int
    more: bool
    request_id: str


def read_credentials(slug, provider="aliyun"):
    if provider not in CREDENTIAL_KEYS or not re.fullmatch(r"[a-z0-9-]{1,40}", slug):
        raise SyncError("credentials_invalid")
    required, optional = CREDENTIAL_KEYS[provider]
    filename = Path(settings.CLOUD_CREDENTIALS_DIR) / (slug + ".json")
    try:
        fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd) as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > 16384:
                raise SyncError("credentials_invalid")
            data = json.load(handle)
        if not isinstance(data, dict) or set(data) - {*required, optional}:
            raise SyncError("credentials_invalid")
        for key in required:
            if not isinstance(data.get(key), str) or not 1 <= len(data[key]) <= 512:
                raise SyncError("credentials_invalid")
        if optional in data and (not isinstance(data[optional], str) or not data[optional]):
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


def date_from_text(value):
    """Tencent reports Beijing wall-clock time as 'YYYY-MM-DD HH:mm:ss'; empty means unknown."""
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise SyncError("invalid_snapshot")
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").date()
    except ValueError:
        raise SyncError("invalid_snapshot") from None


def domain_name(value):
    name = value.encode("idna").decode("ascii").lower().rstrip(".")
    if (
        len(name) > 253
        or "." not in name
        or any(
            not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
            for label in name.split(".")
        )
    ):
        raise ValueError
    return name


def observation(data):
    """One Aliyun QueryDomainList row."""
    try:
        if not isinstance(data, dict):
            raise ValueError
        name = domain_name(data["DomainName"])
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


def tencent_observation(data):
    """One Tencent DescribeDomainNameList row (``DomainList`` in the official SDK)."""
    try:
        if not isinstance(data, dict):
            raise ValueError
        name = domain_name(data["DomainName"])
        # AutoRenew: 0 never set, 1 set, 2 set then switched off. Only 1 means it is on.
        auto = data.get("AutoRenew")
        if auto is not None and (type(auto) is not int or auto not in (0, 1, 2)):
            raise ValueError
        instance = data.get("DomainId") or ""
        status = str(data.get("BuyStatus") or "")
        if not isinstance(instance, str) or len(instance) > 128 or len(status) > 40:
            raise ValueError
        return Observation(
            name,
            instance,
            date_from_text(data.get("ExpirationDate")),
            date_from_text(data.get("CreationDate")),
            None if auto is None else auto == 1,
            status,
        )
    except (KeyError, ValueError, AttributeError, UnicodeError):
        raise SyncError("invalid_snapshot") from None


def parse_aliyun_page(body):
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
    if len(rows) > PAGE_SIZE or (more and not rows):
        raise SyncError("invalid_snapshot")
    try:
        request_id = str(uuid.UUID(body["RequestId"]))
    except (KeyError, ValueError, TypeError, AttributeError):
        raise SyncError("invalid_snapshot") from None
    return Page([observation(row) for row in rows], total, more, request_id)


def tencent_error_code(error):
    code = str(error.get("Code", "")) if isinstance(error, dict) else ""
    if code.startswith(("AuthFailure", "UnauthorizedOperation")):
        return "access_denied"
    if code.startswith(("RequestLimitExceeded", "InternalError", "ServiceUnavailable")):
        return "provider_unavailable"
    return "provider_rejected"


def parse_tencent_page(body, number):
    if not isinstance(body, dict) or not isinstance(body.get("Response"), dict):
        raise SyncError("invalid_snapshot")
    response = body["Response"]
    if "Error" in response:
        raise SyncError(tencent_error_code(response["Error"]))
    total = response.get("TotalCount")
    rows = response.get("DomainSet")
    request_id = response.get("RequestId")
    if (
        type(total) is not int
        or not 0 <= total <= MAX_ITEMS
        or not isinstance(rows, list)
        or len(rows) > PAGE_SIZE
        or not isinstance(request_id, str)
        or not 1 <= len(request_id) <= 64
    ):
        raise SyncError("invalid_snapshot")
    offset = (number - 1) * PAGE_SIZE
    more = offset + len(rows) < total
    if more and not rows:
        raise SyncError("invalid_snapshot")
    return Page([tencent_observation(row) for row in rows], total, more, request_id)


class AliyunDomains:
    def __init__(self, slug):
        from alibabacloud_domain20180129.client import Client
        from alibabacloud_tea_openapi.utils_models import Config

        credentials = read_credentials(slug, "aliyun")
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
                return parse_aliyun_page(response.body.to_map())
            except SyncError:
                raise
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
                transient = status in TRANSIENT_HTTP or code.startswith(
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


def tc3_authorization(secret_id, secret_key, host, content_type, payload, timestamp, service):
    """Tencent Cloud TC3-HMAC-SHA256 for a POST to "/", signing content-type and host.

    Mirrors the official SDK: canonical request, credential scope ``date/service/tc3_request``,
    and the derived signing key chain TC3 + secret -> date -> service -> "tc3_request".
    """
    date = datetime.fromtimestamp(timestamp, UTC).strftime("%Y-%m-%d")
    canonical_request = "\n".join(
        [
            "POST",
            "/",
            "",
            f"content-type:{content_type}\nhost:{host}\n",
            "content-type;host",
            hashlib.sha256(payload).hexdigest(),
        ]
    )
    scope = f"{date}/{service}/tc3_request"
    string_to_sign = "\n".join(
        [
            "TC3-HMAC-SHA256",
            str(timestamp),
            scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )

    def derive(key, message):
        return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()

    signing_key = derive(
        derive(derive(("TC3" + secret_key).encode("utf-8"), date), service), "tc3_request"
    )
    signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    return (
        f"TC3-HMAC-SHA256 Credential={secret_id}/{scope}, "
        f"SignedHeaders=content-type;host, Signature={signature}"
    )


class TencentDomains:
    """DescribeDomainNameList (domain, 2018-08-08) over HTTPS with the standard library."""

    HOST = "domain.tencentcloudapi.com"
    SERVICE = "domain"
    VERSION = "2018-08-08"
    ACTION = "DescribeDomainNameList"
    CONTENT_TYPE = "application/json"

    def __init__(self, slug):
        self.credentials = read_credentials(slug, "tencent")

    def request(self, payload):
        """One signed POST. Returns (status, raw body). Never raises SyncError itself."""
        timestamp = int(time.time())
        body = json.dumps(payload).encode("utf-8")
        headers = {
            "Content-Type": self.CONTENT_TYPE,
            "Host": self.HOST,
            "X-TC-Action": self.ACTION,
            "X-TC-Version": self.VERSION,
            "X-TC-Timestamp": str(timestamp),
            "Authorization": tc3_authorization(
                self.credentials["secret_id"],
                self.credentials["secret_key"],
                self.HOST,
                self.CONTENT_TYPE,
                body,
                timestamp,
                self.SERVICE,
            ),
        }
        if self.credentials.get("token"):
            headers["X-TC-Token"] = self.credentials["token"]
        connection = http.client.HTTPSConnection(
            self.HOST, timeout=10, context=ssl.create_default_context()
        )
        try:
            connection.request("POST", "/", body=body, headers=headers)
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def page(self, number, pulse):
        payload = {"Offset": (number - 1) * PAGE_SIZE, "Limit": PAGE_SIZE}
        for attempt in range(3):
            pulse()
            try:
                status, raw = self.request(payload)
            except (OSError, http.client.HTTPException):
                # Timeouts, DNS, TLS and connection failures; the text may carry no secrets but
                # is never surfaced regardless.
                status, raw = None, b""
            if status is None or status in TRANSIENT_HTTP:
                if attempt == 2:
                    raise SyncError("provider_unavailable")
                time.sleep(2**attempt)
                continue
            try:
                body = json.loads(raw)
            except ValueError:
                raise SyncError(
                    "provider_rejected" if status >= 400 else "invalid_snapshot"
                ) from None
            try:
                return parse_tencent_page(body, number)
            except SyncError as error:
                if error.code != "provider_unavailable" or attempt == 2:
                    raise
                time.sleep(2**attempt)
        raise SyncError("provider_unavailable")


def snapshot(provider, pulse, progress):
    """Read every page, enforce one consistent listing, and return vendor-neutral observations."""
    found = {}
    expected = None
    request_ids = []
    for number in range(1, MAX_ITEMS // PAGE_SIZE + 2):
        page = provider.page(number, pulse)
        if not isinstance(page, Page):
            raise SyncError("invalid_snapshot")
        if expected is not None and page.total != expected:
            raise SyncError("invalid_snapshot")
        expected = page.total
        for item in page.rows:
            if item.name in found:
                raise SyncError("invalid_snapshot")
            found[item.name] = item
        if len(found) > expected:
            raise SyncError("invalid_snapshot")
        request_ids.append(page.request_id)
        progress(number, len(found), request_ids)
        if not page.more:
            if len(found) != expected:
                raise SyncError("invalid_snapshot")
            return list(found.values())
    raise SyncError("invalid_snapshot")
