"""
Django settings for the SiteOps control plane.
"""

import os
from pathlib import Path
from urllib.parse import urlparse

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent


def _env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _env_list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


# SITEOPS_ENV=production turns on the hard checks below: the app refuses to start with
# a development secret, DEBUG on, or no allowed hosts, instead of running insecurely.
SITEOPS_ENV = os.environ.get("SITEOPS_ENV", "development").strip().lower()
PRODUCTION = SITEOPS_ENV == "production"

_DEV_SECRET_KEY = "django-insecure-dev-only-change-me"
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "") or _DEV_SECRET_KEY

DEBUG = _env_bool("DJANGO_DEBUG", not PRODUCTION)

ALLOWED_HOSTS = _env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1")

# Public base URL of this control plane (used in the agent install command; falls back
# to the request host when empty).
SITEOPS_PUBLIC_URL = os.environ.get("SITEOPS_PUBLIC_URL", "").strip().rstrip("/")

if PRODUCTION:
    _problems = []
    if SECRET_KEY == _DEV_SECRET_KEY or len(SECRET_KEY) < 32:
        _problems.append("DJANGO_SECRET_KEY must be set to a random value of at least 32 characters")
    if DEBUG:
        _problems.append("DJANGO_DEBUG must not be enabled")
    if not _env_list("DJANGO_ALLOWED_HOSTS") or "*" in ALLOWED_HOSTS:
        _problems.append("DJANGO_ALLOWED_HOSTS must list the public hostname(s), not be empty or '*'")
    if os.environ.get("POSTGRES_PASSWORD", "") in ("", "siteops_dev_password"):
        _problems.append("POSTGRES_PASSWORD must be set to a non-default value")
    if not SITEOPS_PUBLIC_URL.startswith("https://"):
        _problems.append("SITEOPS_PUBLIC_URL must be the public https:// URL of the control plane")
    if _problems:
        raise ImproperlyConfigured("SITEOPS_ENV=production: " + "; ".join(_problems))

# Application definition

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "channels",
    "rest_framework",
    "corsheaders",
    "django_otp",
    "django_otp.plugins.otp_totp",
    "django_otp.plugins.otp_static",
    "axes",
    # SiteOps feature apps
    "accounts",
    "servers",
    "sitesapp",
    "actions",
    "audit",
    "alerts",
    "logstream",
    "terminal",
    "dashboards",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django_otp.middleware.OTPMiddleware",
    "axes.middleware.AxesMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

AUTHENTICATION_BACKENDS = [
    "axes.backends.AxesBackend",
    "django.contrib.auth.backends.ModelBackend",
]

ROOT_URLCONF = "controlplane.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "controlplane.wsgi.application"
ASGI_APPLICATION = "controlplane.asgi.application"

# Database
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("POSTGRES_DB", "siteops"),
        "USER": os.environ.get("POSTGRES_USER", "siteops"),
        "PASSWORD": os.environ.get("POSTGRES_PASSWORD", "siteops_dev_password"),
        "HOST": os.environ.get("POSTGRES_HOST", "localhost"),
        "PORT": os.environ.get("POSTGRES_PORT", "5432"),
    }
}

REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")

# Shared cache (login throttling counters must be shared by every process).
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": REDIS_URL,
        "KEY_PREFIX": "siteops",
    }
}

CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {
            # redis-py 8 defaults socket_timeout to 5s, which is the same length as the
            # channel layer's blocking read and kills idle WebSockets every 5 seconds.
            "hosts": [{"address": REDIS_URL, "socket_timeout": None}],
        },
    },
}

# Celery
CELERY_BROKER_URL = REDIS_URL
CELERY_RESULT_BACKEND = REDIS_URL
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = "UTC"
# Nothing reads task results; don't let them pile up in Redis.
CELERY_TASK_IGNORE_RESULT = True
CELERY_RESULT_EXPIRES = 3600
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
# A check that hangs (e.g. a slow TLS handshake) must not block the next run forever.
CELERY_TASK_SOFT_TIME_LIMIT = 240
CELERY_TASK_TIME_LIMIT = 300
CELERY_WORKER_MAX_TASKS_PER_CHILD = 1000
# Task paths are string references (alerts.tasks.*) — the alerts app build defines them;
# no import needed here, so no other feature needs to touch this dict.
CELERY_BEAT_SCHEDULE = {
    "check-server-health": {
        "task": "alerts.tasks.check_server_health",
        "schedule": 60.0,
    },
    "check-ssl-expiry": {
        "task": "alerts.tasks.check_ssl_expiry",
        "schedule": 3600.0,
    },
    "check-resource-thresholds": {
        "task": "alerts.tasks.check_resource_thresholds",
        "schedule": 120.0,
    },
    "check-agent-disconnected": {
        "task": "alerts.tasks.check_agent_disconnected",
        "schedule": 60.0,
    },
    "check-site-health": {
        "task": "alerts.tasks.check_site_health",
        "schedule": 60.0,
    },
    "check-site-http": {
        "task": "alerts.tasks.check_site_http",
        "schedule": 120.0,
    },
    "prune-metric-samples": {
        "task": "servers.tasks.prune_metric_samples",
        "schedule": 3600.0,
    },
}

# Server/site metric history (ServerMetricSample / SiteMetricSample) older than this is
# deleted hourly by servers.tasks.prune_metric_samples.
METRICS_RETENTION_DAYS = int(os.environ.get("METRICS_RETENTION_DAYS", "7"))

# Website and certificate checks refuse domains that resolve to private, loopback or
# other non-public addresses, so tenants can't use them to probe this host's network.
# Set to true only on a single-team install that monitors internal sites.
SITEOPS_ALLOW_PRIVATE_CHECKS = _env_bool("SITEOPS_ALLOW_PRIVATE_CHECKS", False)

AUTH_USER_MODEL = "accounts.User"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        # Session auth + CSRF; a non-superuser without a workspace counts as logged out.
        "accounts.authentication.WorkspaceSessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    # Browsable API off outside DEBUG: JSON only.
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
        *(["rest_framework.renderers.BrowsableAPIRenderer"] if DEBUG else []),
    ],
    # Scoped throttles, applied by the views that name a scope (accounts: login, reauth,
    # 2FA verify). Keyed by user id, or client IP when anonymous. `signup` is always
    # keyed by client IP (accounts.views.SignupRateThrottle).
    "DEFAULT_THROTTLE_RATES": {
        "auth": os.environ.get("SITEOPS_AUTH_THROTTLE", "20/min"),
        "signup": os.environ.get("SITEOPS_SIGNUP_THROTTLE", "5/hour"),
    },
    # Reverse proxies in front of the app: the client IP is the last X-Forwarded-For
    # entry added by our own proxy. 0 = ignore the header (direct connections).
    "NUM_PROXIES": int(os.environ.get("SITEOPS_NUM_PROXIES", "1" if PRODUCTION else "0")),
}

# Public sign-up: anyone can create their own workspace and become its admin
# (POST /api/accounts/signup/). Set false to close it; existing users are unaffected.
SITEOPS_ALLOW_SIGNUP = _env_bool("SITEOPS_ALLOW_SIGNUP", True)

# django-axes
AXES_FAILURE_LIMIT = 5
AXES_COOLOFF_TIME = 1  # hours
AXES_LOCKOUT_PARAMETERS = [["username", "ip_address"]]

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = os.environ.get("DJANGO_STATIC_ROOT", str(BASE_DIR / "staticfiles"))
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Web Push (VAPID) — fill in real keys via env before enabling push alerts
WEBPUSH_VAPID_PUBLIC_KEY = os.environ.get("WEBPUSH_VAPID_PUBLIC_KEY", "")
WEBPUSH_VAPID_PRIVATE_KEY = os.environ.get("WEBPUSH_VAPID_PRIVATE_KEY", "")
WEBPUSH_VAPID_ADMIN_EMAIL = os.environ.get("WEBPUSH_VAPID_ADMIN_EMAIL", "admin@example.com")

# Where /install.sh and /agent/* are served from, and the public base URL used in the
# install command (falls back to the request host when empty).
AGENT_SOURCE_DIR = os.environ.get("SITEOPS_AGENT_SOURCE_DIR", str(BASE_DIR.parent / "agent"))

# Cross-origin browser access. In production the frontend is served from the same
# origin as the API (reverse proxy), so these default to just the public URL.
_default_origins = "" if PRODUCTION else "http://localhost:3000"
CORS_ALLOWED_ORIGINS = _env_list("CORS_ALLOWED_ORIGINS", _default_origins)
CORS_ALLOW_CREDENTIALS = True
CSRF_TRUSTED_ORIGINS = _env_list("CSRF_TRUSTED_ORIGINS", _default_origins)
if SITEOPS_PUBLIC_URL:
    _public = urlparse(SITEOPS_PUBLIC_URL)
    _public_origin = f"{_public.scheme}://{_public.netloc}"
    if _public_origin not in CSRF_TRUSTED_ORIGINS:
        CSRF_TRUSTED_ORIGINS.append(_public_origin)

# -- transport / cookie security ---------------------------------------------------
# TLS is terminated by the reverse proxy, which sets X-Forwarded-Proto.
SECURE_COOKIES = _env_bool("SITEOPS_SECURE_COOKIES", PRODUCTION)
if _env_bool("SITEOPS_BEHIND_PROXY", PRODUCTION):
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_COOKIE_SECURE = SECURE_COOKIES
CSRF_COOKIE_SECURE = SECURE_COOKIES
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
# The frontend reads the CSRF cookie to send X-CSRFToken, so it can't be HttpOnly.
CSRF_COOKIE_HTTPONLY = False
# This tool can restart containers and open root shells: keep sessions short-lived.
SESSION_COOKIE_AGE = int(os.environ.get("SITEOPS_SESSION_HOURS", "72")) * 3600
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"
if PRODUCTION:
    SECURE_HSTS_SECONDS = int(os.environ.get("SITEOPS_HSTS_SECONDS", str(60 * 60 * 24 * 365)))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = _env_bool("SITEOPS_HSTS_INCLUDE_SUBDOMAINS", False)

# `manage.py check --deploy` warnings that are handled elsewhere, so CI can fail on any
# other warning: W008 -- Caddy redirects HTTP to HTTPS before Django sees the request;
# W005/W021 -- HSTS for subdomains / preload-list submission is the operator's choice
# (SITEOPS_HSTS_INCLUDE_SUBDOMAINS), not a safe default for someone else's domain.
SILENCED_SYSTEM_CHECKS = ["security.W008", "security.W005", "security.W021"]

# Request bodies are small JSON documents; cap them well below Django's default.
DATA_UPLOAD_MAX_MEMORY_SIZE = 1024 * 1024

# -- logging: everything to stderr, collected by the container runtime ----------------
LOG_LEVEL = os.environ.get("SITEOPS_LOG_LEVEL", "INFO").upper()
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "plain": {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s"},
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "plain"},
    },
    "root": {"handlers": ["console"], "level": LOG_LEVEL},
    "loggers": {
        "django": {"handlers": ["console"], "level": "INFO", "propagate": False},
        "django.security": {"handlers": ["console"], "level": "WARNING", "propagate": False},
    },
}
