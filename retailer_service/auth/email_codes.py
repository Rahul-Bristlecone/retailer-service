"""Emailed 6-digit codes: proving a registration's email address ("verify") and resetting a password ("reset").

A code is stored only as an HMAC of its purpose, the retailer id and the code, keyed with JWT_SECRET_KEY, so the
table alone gives no code away. Each retailer has at most one live code per purpose, and sending another replaces it.
A code works for EMAIL_CODE_TTL_MINUTES after it was sent and until EMAIL_CODE_MAX_ATTEMPTS wrong guesses; using it
deletes it. Another code may be sent EMAIL_CODE_RESEND_SECONDS after the last one (callers decide when that applies).
"""

import hashlib
import hmac
import secrets
from datetime import timedelta
from html import escape

from flask import current_app
from sqlalchemy import delete, select

from retailer_service.auth.models import EmailCode, Retailer
from retailer_service.common.clock import as_utc, utcnow
from retailer_service.common.mail import send_email
from retailer_service.extensions.database import db

VERIFY = "verify"
RESET = "reset"

PRODUCT = "Retailer Portal"

_SUBJECTS = {
    VERIFY: f"Your {PRODUCT} verification code",
    RESET: f"Your {PRODUCT} password reset code",
}
# The emails' paragraphs, for the plain text and the HTML alike; the HTML shows {code} in bold.
_PARAGRAPHS = {
    VERIFY: (
        "Hello {name},",
        "Your {product} verification code is {code}.",
        "Enter it in GodaamPe to finish registering. It expires in {minutes} minutes.",
        "If you didn't register, you can ignore this email.",
        "GodaamPe",
    ),
    RESET: (
        "Hello {name},",
        "Your {product} password reset code is {code}.",
        "Enter it in GodaamPe to choose a new password. It expires in {minutes} minutes.",
        "If you didn't ask to reset your password, you can ignore this email. Your password has not changed.",
        "GodaamPe",
    ),
}


def _bodies(purpose: str, name: str, code: str, minutes: int) -> tuple[str, list[str]]:
    """(plain text, HTML paragraphs) of the email carrying `code`: the same words, with the code in bold and the
    name escaped in the HTML."""
    values = {"name": name, "product": PRODUCT, "code": code, "minutes": minutes}
    paragraphs = _PARAGRAPHS[purpose]
    text = "\n\n".join(paragraph.format(**values) for paragraph in paragraphs)
    html_values = {key: escape(str(value)) for key, value in values.items()} | {"code": f"<strong>{code}</strong>"}
    return text, [escape(paragraph, quote=False).format(**html_values) for paragraph in paragraphs]


def recently_sent(retailer: Retailer, purpose: str) -> bool:
    """Whether a code for this purpose went out less than EMAIL_CODE_RESEND_SECONDS ago.

    Locks the retailer's row until the transaction ends, so two requests can't both pass this check and both send.
    """
    _lock(retailer)
    sent_at = db.session.scalar(
        select(EmailCode.created_at).where(EmailCode.retailer_id == retailer.id, EmailCode.purpose == purpose)
    )
    cooldown = timedelta(seconds=current_app.config["EMAIL_CODE_RESEND_SECONDS"])
    return sent_at is not None and as_utc(sent_at) > utcnow() - cooldown


def issue_and_send(retailer: Retailer, purpose: str) -> bool:
    """Creates (or replaces) the retailer's code for this purpose, commits, and emails it. Returns whether it was sent.

    When sending fails the code is deleted again, so a failed send neither leaves a code nor starts the cooldown.
    """
    _lock(retailer)
    code = f"{secrets.randbelow(1_000_000):06d}"
    now = utcnow()
    ttl_minutes = current_app.config["EMAIL_CODE_TTL_MINUTES"]
    record = db.session.scalars(
        select(EmailCode).where(EmailCode.retailer_id == retailer.id, EmailCode.purpose == purpose)
    ).first()
    if record is None:
        record = EmailCode(retailer_id=retailer.id, purpose=purpose)
        db.session.add(record)
    record.code_hash = _digest(purpose, retailer.id, code)
    record.attempts = 0
    record.created_at = now
    record.expires_at = now + timedelta(minutes=ttl_minutes)
    db.session.flush()
    record_id, code_hash = record.id, record.code_hash
    to = retailer.email
    body, html_paragraphs = _bodies(purpose, retailer.contact_person, code, ttl_minutes)
    db.session.commit()

    if send_email(to, _SUBJECTS[purpose], body, html_paragraphs):
        return True
    # Only this code: a newer one sent meanwhile stays.
    db.session.execute(delete(EmailCode).where(EmailCode.id == record_id, EmailCode.code_hash == code_hash))
    db.session.commit()
    return False


def check_code(retailer: Retailer, purpose: str, code) -> bool:
    """Whether code is the retailer's live code for this purpose.

    Spaces are ignored; anything but 6 digits is wrong without counting a guess. A wrong guess at a live code is
    counted and committed. The right code is deleted; the caller commits that with whatever the code allowed.
    """
    code = "".join(code.split()) if isinstance(code, str) else ""
    if len(code) != 6 or not (code.isascii() and code.isdigit()):
        return False
    record = db.session.scalars(
        # The row lock makes concurrent guesses wait for each other, so none goes uncounted.
        select(EmailCode).where(EmailCode.retailer_id == retailer.id, EmailCode.purpose == purpose).with_for_update()
    ).first()
    if (
        record is None
        or record.attempts >= current_app.config["EMAIL_CODE_MAX_ATTEMPTS"]
        or as_utc(record.expires_at) <= utcnow()
    ):
        return False
    if not hmac.compare_digest(record.code_hash, _digest(purpose, retailer.id, code)):
        record.attempts += 1
        db.session.commit()
        return False
    db.session.delete(record)
    return True


def _digest(purpose: str, retailer_id: int, code: str) -> str:
    key = current_app.config["JWT_SECRET_KEY"].encode()
    return hmac.new(key, f"{purpose}:{retailer_id}:{code}".encode(), hashlib.sha256).hexdigest()


def _lock(retailer: Retailer) -> None:
    # PostgreSQL holds the lock until commit or rollback; SQLite ignores FOR UPDATE (and has one writer anyway).
    db.session.execute(select(Retailer.id).where(Retailer.id == retailer.id).with_for_update())
