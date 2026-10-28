import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

from .secrets import get_provider
from .startup import entries, positive_int, production_problems, truthy

BASE_DIR = Path(__file__).resolve().parent.parent
APP_ENV = os.environ.get("APP_ENV", "development")
if APP_ENV not in {"development", "test", "production"}:
    raise ImproperlyConfigured("APP_ENV must be development, test or production.")
IS_PRODUCTION = APP_ENV == "production"

SECRET_PROVIDER = get_provider()
if IS_PRODUCTION:
    # Refuse to boot on an unsafe production environment rather than degrading quietly.
    problems = production_problems(os.environ)
    if problems:
        raise ImproperlyConfigured("生产配置不合规：" + "；".join(problems))
SECRET_KEY = SECRET_PROVIDER.read("DJANGO_SECRET_KEY", minimum_length=50)
DEBUG = False
ENABLE_DEMO = truthy(os.environ.get("ENABLE_DEMO", "false"))
ENABLE_CLOUD_SYNC = truthy(os.environ.get("ENABLE_CLOUD_SYNC", "false"))
ENABLE_NOTIFICATIONS = truthy(os.environ.get("ENABLE_NOTIFICATIONS", "false"))
CLOUD_CREDENTIALS_DIR = os.environ.get("CLOUD_CREDENTIALS_DIR", "/run/cloud_credentials").strip()
NOTIFY_CREDENTIALS_DIR = os.environ.get("NOTIFY_CREDENTIALS_DIR", "/run/notify_credentials").strip()
AUDIT_CREDENTIALS_DIR = os.environ.get("AUDIT_CREDENTIALS_DIR", "/run/audit_credentials").strip()
AUDIT_SINK = os.environ.get("AUDIT_SINK", "none").strip().lower() or "none"
AUDIT_SINK_URL = os.environ.get("AUDIT_SINK_URL", "").strip()
AUDIT_SINK_ADDRESS = os.environ.get("AUDIT_SINK_ADDRESS", "").strip()
AUDIT_REQUIRE_SINK = truthy(os.environ.get("AUDIT_REQUIRE_SINK", "false"))
BACKUP_STATE_FILE = os.environ.get("BACKUP_STATE_FILE", "").strip()
RELEASE_VERSION = os.environ.get("RELEASE_VERSION", "").strip()
RELEASE_COMMIT = os.environ.get("RELEASE_COMMIT", "").strip()
ALERT_RECIPIENTS = entries(os.environ.get("ALERT_RECIPIENTS", ""))
ALERT_SILENCE_MINUTES = positive_int(os.environ.get("ALERT_SILENCE_MINUTES"), 60)
BACKUP_MAX_AGE_HOURS = positive_int(os.environ.get("BACKUP_MAX_AGE_HOURS"), 26)
AUDIT_LAG_ALERT_SECONDS = positive_int(os.environ.get("AUDIT_LAG_ALERT_SECONDS"), 300)
SYNC_STALE_HOURS = positive_int(os.environ.get("SYNC_STALE_HOURS"), 26)
SCAN_STALE_HOURS = positive_int(os.environ.get("SCAN_STALE_HOURS"), 30)
ALLOWED_HOSTS = entries(os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,api")) or [
    "localhost"
]
INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "rest_framework",
    "inventory",
    "accounts",
    "cloudsync",
    "reminders",
]
MIDDLEWARE = [
    "config.middleware.RequestLogMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "config.middleware.StatelessHealthMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("DB_NAME", "domain_management"),
        "USER": os.environ.get("DB_USER", "domain_app"),
        "PASSWORD": SECRET_PROVIDER.read("DB_PASSWORD"),
        "HOST": os.environ.get("DB_HOST", "db"),
        "PORT": os.environ.get("DB_PORT", "5432"),
        "CONN_MAX_AGE": 60,
        "OPTIONS": {"connect_timeout": 5},
    }
}
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["accounts.authentication.VerifiedSessionAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "EXCEPTION_HANDLER": "config.errors.api_exception_handler",
    "UNAUTHENTICATED_USER": None,
}
LANGUAGE_CODE = "zh-hans"
TIME_ZONE = "Asia/Shanghai"
USE_I18N = True
USE_TZ = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
DATA_UPLOAD_MAX_MEMORY_SIZE = 64 * 1024
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_SECURE = os.environ.get("HTTPS_ENABLED", "false").lower() == "true"
CSRF_COOKIE_SECURE = SESSION_COOKIE_SECURE
CSRF_USE_SESSIONS = True
CSRF_FAILURE_VIEW = "config.errors.csrf_failure"
SESSION_COOKIE_AGE = 8 * 60 * 60
CSRF_TRUSTED_ORIGINS = [
    value for value in os.environ.get("CSRF_TRUSTED_ORIGINS", "").split(",") if value
]
if SESSION_COOKIE_SECURE:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 12},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
CSRF_COOKIE_SAMESITE = "Lax"
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"json": {"()": "config.middleware.JsonFormatter"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "json"}},
    "root": {"handlers": ["console"], "level": "INFO"},
}
