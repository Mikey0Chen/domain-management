import json
import logging
import time
import uuid
from datetime import UTC, datetime


class JsonFormatter(logging.Formatter):
    def format(self, record):
        request = getattr(record, "request", None)
        framework_request = record.name == "django.request" or record.name.startswith(
            "django.security"
        )
        payload = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            # Framework messages can include attacker-controlled paths, hosts or referers.
            "message": "request_rejected" if framework_request else record.getMessage(),
        }
        if framework_request:
            payload["status"] = getattr(record, "status_code", None)
            payload["request_id"] = getattr(request, "request_id", None)
        payload.update(getattr(record, "event", {}))
        return json.dumps(payload, ensure_ascii=False)


class StatelessHealthMiddleware:
    """Health probes remain independent of session storage, including during DB outages."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from inventory.views import live, ready

        if request.path_info == "/api/health/live":
            return live(request)
        if request.path_info == "/api/health/ready":
            return ready(request)
        return self.get_response(request)


class RequestLogMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.request_id = str(uuid.uuid4())
        started = time.monotonic()
        response = self.get_response(request)
        response["X-Request-ID"] = request.request_id
        response["Cache-Control"] = "no-store"
        # Do not include query strings, headers, bodies, credentials or arbitrary URL segments.
        route = getattr(getattr(request, "resolver_match", None), "route", "unmatched")
        logging.getLogger("http.access").info(
            "request_completed",
            extra={
                "event": {
                    "request_id": request.request_id,
                    "method": request.method,
                    "route": route,
                    "status": response.status_code,
                    "duration_ms": round((time.monotonic() - started) * 1000),
                }
            },
        )
        return response
