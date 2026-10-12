from accounts import audit
from django.http import JsonResponse
from rest_framework.response import Response
from rest_framework.views import exception_handler


def api_exception_handler(exc, context):
    response = exception_handler(exc, context)
    request_id = getattr(context.get("request"), "request_id", None)
    if response is None:
        return Response({"error": "服务暂时不可用", "request_id": request_id}, status=500)
    if response.status_code in {401, 403, 404}:
        request = context.get("request")
        route = getattr(getattr(request, "resolver_match", None), "route", "unmatched")
        try:
            audit.record(
                request,
                "access.denied",
                object_type="route",
                object_id=route,
                outcome="denied",
                changes={"method": request.method, "status": response.status_code},
            )
        except Exception:
            return Response({"error": "服务暂时不可用", "request_id": request_id}, status=503)
    response.data = {"error": response.data, "request_id": request_id}
    return response


def csrf_failure(request, reason=""):
    try:
        audit.record(request, "auth.csrf_denied", outcome="denied")
    except Exception:
        return JsonResponse({"error": "服务暂时不可用"}, status=503)
    return JsonResponse({"error": "请求验证失败，请刷新页面后重试。"}, status=403)
