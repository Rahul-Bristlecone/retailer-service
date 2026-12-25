import os
import re
from datetime import timedelta, timezone


def utc_offset(value: str) -> timezone:
    """"+05:30" → a fixed-offset timezone (the supplier service reads BUSINESS_UTC_OFFSET the same way)."""
    match = re.fullmatch(r"([+-])(\d{2}):(\d{2})", value.strip())
    if match is None:
        raise ValueError(f"BUSINESS_UTC_OFFSET must look like +05:30, not {value!r}.")
    sign, hours, minutes = match.groups()
    offset = timedelta(hours=int(hours), minutes=int(minutes))
    return timezone(-offset if sign == "-" else offset)


def _env(name: str, default: str | None = None) -> str | None:
    """The variable's value, or default when it is unset or empty (.env.example leaves optional ones empty)."""
    return os.environ.get(name) or default


class Config:
    CART_HOLD_MINUTES = int(_env("CART_HOLD_MINUTES", "15"))
    if not 1 <= CART_HOLD_MINUTES <= 1440:
        raise ValueError("CART_HOLD_MINUTES must be between 1 and 1440.")

    SQLALCHEMY_DATABASE_URI = os.environ.get("DATABASE_URL")
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}

    # Schema that holds the supplier service's tables. The two views this service reads stay in public.
    SUPPLIER_SCHEMA = os.environ.get("SUPPLIER_SCHEMA", "supplier")

    # The suppliers' business day, which dates their ledgers: an online order is on the ledger the business day it was
    # invoiced (Balances, balances/service.py). Set it as the supplier service's BUSINESS_UTC_OFFSET; India unless set.
    BUSINESS_TIMEZONE = utc_offset(_env("BUSINESS_UTC_OFFSET", "+05:30"))

    # Where the supplier service serves product photos (GET <base>/media/products/<file>).
    # Unset, products have no image and the client shows its placeholder.
    SUPPLIER_MEDIA_BASE_URL = os.environ.get("SUPPLIER_MEDIA_BASE_URL")

    # Werkzeug hash method for new passwords. Tests use a cheap one; check_password_hash reads it from each hash.
    PASSWORD_HASH_METHOD = "scrypt"

    # The largest business logo registration accepts. The client (BusinessLogo.MaxBytes) uses the same limit.
    LOGO_MAX_BYTES = 512 * 1024

    JWT_SECRET_KEY = os.environ.get("JWT_SECRET_KEY")
    JWT_ACCESS_TOKEN_EXPIRES = timedelta(hours=int(os.environ.get("JWT_EXPIRES_HOURS", "8")))
    # How long a session survives without use. Each refresh issues a new refresh token with this lifetime.
    REFRESH_TOKEN_EXPIRES = timedelta(days=int(os.environ.get("REFRESH_TOKEN_EXPIRES_DAYS", "30")))
    JWT_TOKEN_LOCATION = ["headers"]
    # Audience and issuer stop a supplier-portal token from being accepted here, even if a key leaks.
    JWT_ENCODE_AUDIENCE = JWT_DECODE_AUDIENCE = "retailer-portal"
    JWT_ENCODE_ISSUER = JWT_DECODE_ISSUER = "retailer-service"

    # Email (verification and password reset codes, common/mail.py). MAIL_BACKEND is "smtp" when MAIL_SMTP_HOST is
    # set, else "log" (the email, code included, goes to the service's log); create_app() decides when it is unset.
    # MAIL_BACKEND may force either, and tests use "memory".
    MAIL_BACKEND = _env("MAIL_BACKEND")
    MAIL_SMTP_HOST = _env("MAIL_SMTP_HOST")
    MAIL_SMTP_PORT = int(_env("MAIL_SMTP_PORT", "587"))
    MAIL_SMTP_USERNAME = _env("MAIL_SMTP_USERNAME")
    MAIL_SMTP_PASSWORD = _env("MAIL_SMTP_PASSWORD")
    # starttls, ssl (implicit TLS, such as port 465) or none.
    MAIL_SMTP_SECURITY = _env("MAIL_SMTP_SECURITY", "starttls").lower()
    MAIL_FROM = _env("MAIL_FROM", "GodaamPe <no-reply@localhost>")
    MAIL_TIMEOUT_SECONDS = float(_env("MAIL_TIMEOUT_SECONDS", "10"))

    # Emailed 6-digit codes (auth/email_codes.py): how long one works, how soon another may be sent, and how many
    # wrong guesses kill it.
    EMAIL_CODE_TTL_MINUTES = int(_env("EMAIL_CODE_TTL_MINUTES", "15"))
    EMAIL_CODE_RESEND_SECONDS = int(_env("EMAIL_CODE_RESEND_SECONDS", "60"))
    EMAIL_CODE_MAX_ATTEMPTS = int(_env("EMAIL_CODE_MAX_ATTEMPTS", "5"))

    # Supplier connection codes are 6 digits, so guessing is limited (connections/service.py): after this many codes no
    # supplier issued, within this many minutes of the first, the retailer's codes are refused until those minutes end.
    CONNECTION_CODE_MAX_FAILURES = int(_env("CONNECTION_CODE_MAX_FAILURES", "10"))
    CONNECTION_CODE_FAILURE_WINDOW_MINUTES = int(_env("CONNECTION_CODE_FAILURE_WINDOW_MINUTES", "60"))
