from __future__ import annotations

import os
from pathlib import Path

import dj_database_url
from dotenv import load_dotenv

# Load .env before any env var is read below.
# - `manage.py` also calls load_dotenv, but pytest doesn't run manage.py —
#   pytest-django imports this module directly, so we must load here too.
# - load_dotenv's default (override=False) means shell-exported env vars win
#   over .env values. In prod (systemd/Docker), the env is authoritative.
# - Idempotent: calling from manage.py/wsgi.py/asgi.py again is harmless.
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-insecure-change-me")

DEBUG = os.environ.get("DJANGO_DEBUG", "0") == "1"

ALLOWED_HOSTS = [
    h.strip()
    for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
    if h.strip()
]

CSRF_TRUSTED_ORIGINS = [
    o.strip()
    for o in os.environ.get("CSRF_TRUSTED_ORIGINS", "").split(",")
    if o.strip()
]

# apps.core is added in Stage 1 finish (file 7).
INSTALLED_APPS = [
    "corsheaders",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "apps.core",
    "apps.users",
    "apps.zones",
    "apps.chopsmart",
    "apps.orders",
    "apps.notifications",
    "apps.chowdeck",
]

AUTH_USER_MODEL = "users.User"

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "apps.core.middleware.ETagMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "marrigold.urls"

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

WSGI_APPLICATION = "marrigold.wsgi.application"
ASGI_APPLICATION = "marrigold.asgi.application"

_db_url = os.environ.get("DATABASE_URL", "").strip()
if _db_url:
    DATABASES = {"default": dj_database_url.parse(_db_url, conn_max_age=60)}
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-ng"
TIME_ZONE = "Africa/Lagos"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --- JWT ---
JWT_SECRET = os.environ.get("JWT_SECRET", SECRET_KEY)
JWT_ALGORITHM = "HS256"
JWT_TTL_DAYS = int(os.environ.get("JWT_TTL_DAYS", "30"))

# --- OTP ---
OTP_TTL_MINUTES = int(os.environ.get("OTP_TTL_MINUTES", "5"))
OTP_MAX_ATTEMPTS = int(os.environ.get("OTP_MAX_ATTEMPTS", "3"))
OTP_RATE_LIMIT_WINDOW_MINUTES = int(os.environ.get("OTP_RATE_LIMIT_WINDOW_MINUTES", "10"))
OTP_RATE_LIMIT_MAX = int(os.environ.get("OTP_RATE_LIMIT_MAX", "3"))

# --- Coins ---
BONUS_COIN_EXPIRY_DAYS = int(os.environ.get("BONUS_COIN_EXPIRY_DAYS", "60"))
WITHDRAWAL_MIN_KOBO = int(os.environ.get("WITHDRAWAL_MIN_KOBO", "50000"))
WITHDRAWAL_MAX_PER_DAY = int(os.environ.get("WITHDRAWAL_MAX_PER_DAY", "2"))
WITHDRAWAL_CAP_30D_KOBO = int(os.environ.get("WITHDRAWAL_CAP_30D_KOBO", "5000000"))

# --- Paystack ---
# Empty = StubPaymentProcessor stays registered (dev/test default).
# Set in prod to activate PaystackProcessor via apps.chopsmart.apps.ready().
PAYSTACK_SECRET_KEY = os.environ.get("PAYSTACK_SECRET_KEY", "").strip()
PAYSTACK_WEBHOOK_SECRET = os.environ.get("PAYSTACK_WEBHOOK_SECRET", "").strip()

# --- Payments ---
PAYMENT_MIN_KOBO = int(os.environ.get("PAYMENT_MIN_KOBO", "10000"))      # ₦100
PAYMENT_MAX_KOBO = int(os.environ.get("PAYMENT_MAX_KOBO", "50000000"))   # ₦500,000
PAYMENT_CALLBACK_URL = os.environ.get("PAYMENT_CALLBACK_URL", "").strip()


# --- Smart Pricing ---
# All money is integer kobo. All rates are basis points (1 bp = 0.01%).
PRICING_MARKUP_BPS = int(os.environ.get("PRICING_MARKUP_BPS", "550"))
PRICING_ROUND_STEP_KOBO = int(os.environ.get("PRICING_ROUND_STEP_KOBO", "500"))
PAYSTACK_RATE_BPS = int(os.environ.get("PAYSTACK_RATE_BPS", "150"))
PAYSTACK_FLAT_KOBO = int(os.environ.get("PAYSTACK_FLAT_KOBO", "10000"))
PAYSTACK_FLAT_THRESHOLD_KOBO = int(
    os.environ.get("PAYSTACK_FLAT_THRESHOLD_KOBO", "250000")
)
PAYSTACK_FEE_CAP_KOBO = int(
    os.environ.get("PAYSTACK_FEE_CAP_KOBO", "200000")
)
PRICING_LOSS_LIMIT_KOBO = int(
    os.environ.get("PRICING_LOSS_LIMIT_KOBO", "1000")
)
MIN_ORDER_CARD_KOBO = int(os.environ.get("MIN_ORDER_CARD_KOBO", "250000"))
MIN_ORDER_COINS_KOBO = int(os.environ.get("MIN_ORDER_COINS_KOBO", "100000"))
MAX_ORDER_CARD_KOBO = int(os.environ.get("MAX_ORDER_CARD_KOBO", "5000000"))
MIN_TOPUP_KOBO = int(os.environ.get("MIN_TOPUP_KOBO", "250000"))
SMART_DISCOUNT_LABEL = os.environ.get(
    "SMART_DISCOUNT_LABEL", "Smart Discount"
).strip()
# Validation runs in apps.chopsmart.apps.ready() — not here, so the
# pricing module can be imported lazily after settings is fully loaded.

TOPUP_PROCESSING_FEE_KOBO = int(
    os.environ.get("TOPUP_PROCESSING_FEE_KOBO", "10000")
)


# --- Notifications ---
TERMII_API_KEY = os.environ.get("TERMII_API_KEY", "").strip()
TERMII_SENDER_ID = os.environ.get("TERMII_SENDER_ID", "MarriGold").strip()
TERMII_BASE_URL = os.environ.get(
    "TERMII_BASE_URL", "https://api.ng.termii.com"
).strip()

# --- Resend (email) ---

RESEND_API_KEY = os.environ.get("RESEND_API_KEY", "").strip()
RESEND_FROM_EMAIL = os.environ.get(
    "RESEND_FROM_EMAIL", "noreply@marrigold.com.ng"
).strip()
RESEND_ORDER_FROM_EMAIL = os.environ.get(
    "RESEND_ORDER_FROM_EMAIL", "kitchen@marrigold.com.ng"
).strip()
RESEND_BASE_URL = os.environ.get(
    "RESEND_BASE_URL", "https://api.resend.com"
).strip()

# --- Chowdeck (marketplace order ingestion) ---
# Empty API_KEY or MERCHANT_REF = stub mode, no network calls.
# Webhook signature verification REQUIRES CHOWDECK_WEBHOOK_SECRET to be set;
# if unset, the webhook endpoint refuses all incoming requests (fail-closed).
CHOWDECK_API_KEY = os.environ.get("CHOWDECK_API_KEY", "").strip()
CHOWDECK_MERCHANT_REF = os.environ.get("CHOWDECK_MERCHANT_REF", "").strip()
CHOWDECK_WEBHOOK_SECRET = os.environ.get("CHOWDECK_WEBHOOK_SECRET", "").strip()
CHOWDECK_BASE_URL = os.environ.get(
    "CHOWDECK_BASE_URL", "https://api.chowdeck.com"
).rstrip("/")

# Production hardening — only when DEBUG is off
if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 60 * 60 * 24 * 30
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"

# --- OAuth ---
GOOGLE_OAUTH_CLIENT_ID = os.environ.get(
    "GOOGLE_OAUTH_CLIENT_ID", ""
).strip()
    
# --- CORS ---
# Comma-separated list of allowed origins. No wildcards.
# Dev default covers localhost:3000 (Next.js). Prod must set explicitly.
_cors_env = os.environ.get(
    "CORS_ALLOWED_ORIGINS",
    "http://localhost:3000,http://127.0.0.1:3000",
)
CORS_ALLOWED_ORIGINS = [
    o.strip() for o in _cors_env.split(",") if o.strip()
]
# Never true — we use bearer tokens, not cookies.
CORS_ALLOW_CREDENTIALS = False
# Expose headers the front end needs to read on responses.
CORS_EXPOSE_HEADERS = ["ETag"]

# --- Sentry (optional) ---
SENTRY_DSN = os.environ.get("SENTRY_DSN", "").strip()


def _configure_sentry():
    """Initialize Sentry if SENTRY_DSN is set. No-op otherwise.

    Extracted so tests can verify the config shape without spinning up
    the real Sentry SDK.
    """
    dsn = os.environ.get("SENTRY_DSN", "").strip()
    if not dsn:
        return None

    import sentry_sdk
    from sentry_sdk.integrations.django import DjangoIntegration

    sentry_sdk.init(
        dsn=dsn,
        integrations=[DjangoIntegration()],
        environment=os.environ.get("SENTRY_ENVIRONMENT", "development"),
        traces_sample_rate=float(
            os.environ.get("SENTRY_TRACES_SAMPLE_RATE", "0.0")
        ),
        send_default_pii=False,
    )
    return sentry_sdk


_configure_sentry()

# --- JWT secret length check ---
def _validate_jwt_secret(secret: str, debug: bool) -> None:
    """Fail fast if JWT_SECRET is weak in production. Silent in dev."""
    if debug:
        return
    if len(secret) < 32:
        from django.core.exceptions import ImproperlyConfigured

        raise ImproperlyConfigured(
            f"JWT_SECRET must be at least 32 bytes in production "
            f"(current: {len(secret)} bytes). Generate one with: "
            f"python -c 'import secrets; print(secrets.token_urlsafe(48))'"
        )


_validate_jwt_secret(JWT_SECRET, DEBUG)

# --- Procrastinate (background tasks) ---
# Gated by env var. Default off: dev/test run synchronously, no Procrastinate
# tables required. Set PROCRASTINATE_ENABLED=1 in production.
PROCRASTINATE_ENABLED = os.environ.get(
    "PROCRASTINATE_ENABLED", "0"
) == "1"

if PROCRASTINATE_ENABLED:
    PROCRASTINATE_DATABASE_URL = os.environ.get(
        "PROCRASTINATE_DATABASE_URL",
        os.environ.get("DATABASE_URL", ""),
    ).strip()
    PROCRASTINATE_APP = "apps.core.tasks.app"
    # Import paths where Procrastinate finds registered tasks.
    PROCRASTINATE_IMPORT_PATHS = {
        "marrigold": [
            "apps.core.tasks",
            "apps.chopsmart.tasks",
            "apps.notifications.tasks",
        ],
    }