"""Sign-in sessions: short-lived access tokens (JWTs), renewed with rotating refresh tokens.

A refresh token is a random string, and only its SHA-256 digest is stored. Exchanging it marks it used and issues a
new one in the same session, so each token works once. If a used token comes back, a copy exists, and the whole session
is revoked: whoever holds it, thief or retailer, has to sign in again. Access tokens carry the session id (`sid`), so
revoking a session rejects its access tokens straight away too (extensions/jwt.py).
"""

import hashlib
import secrets
import uuid
from datetime import UTC, datetime

from flask import current_app
from flask_jwt_extended import create_access_token, decode_token
from sqlalchemy import delete, select, update

from retailer_service.auth.models import RefreshToken, Retailer
from retailer_service.common.clock import as_utc, utcnow
from retailer_service.common.errors import ApiError
from retailer_service.extensions.database import db

SESSION_EXPIRED = "Your session has expired. Please sign in again."


def session_expired() -> ApiError:
    """The 401 for a refresh token that can't be used: the same answer an expired access token gets."""
    return ApiError(401, "Unauthorized", SESSION_EXPIRED)


def start_session(retailer: Retailer) -> dict:
    """Signs the retailer in on a new device: a new session and its first token pair."""
    _forget_expired(retailer.id)
    return _issue(retailer, uuid.uuid4().hex)


def refresh_session(refresh_token: str) -> dict:
    """Exchanges a refresh token for a new token pair in the same session."""
    record = db.session.scalars(
        # The row lock makes a concurrent second use of the same token wait, then see it as used.
        select(RefreshToken).where(RefreshToken.token_hash == _digest(refresh_token)).with_for_update()
    ).first()
    # Its session too: ending a session revokes the tokens there are at that moment, so a renewal running alongside a
    # sign-out or password change elsewhere can add one the revocation missed. The session has ended all the same
    # (extensions/jwt.py refuses its access tokens), so that token mustn't renew it.
    if record is None or record.revoked_at is not None or is_session_revoked(record.session_id):
        raise session_expired()
    if record.used_at is not None:
        _revoke(RefreshToken.session_id == record.session_id)
        db.session.commit()
        raise session_expired()
    now = utcnow()
    if as_utc(record.expires_at) <= now:
        raise session_expired()

    # Deleting the account deletes its tokens too; this is the guard if one were ever left.
    retailer = db.session.get(Retailer, record.retailer_id)
    if retailer is None or retailer.deleted_at is not None:
        raise session_expired()

    record.used_at = now
    _forget_expired(record.retailer_id)
    return _issue(retailer, record.session_id)


def end_session(refresh_token: str) -> None:
    """Signs out the device that holds this refresh token. An unknown token is ignored."""
    session_id = db.session.scalar(
        select(RefreshToken.session_id).where(RefreshToken.token_hash == _digest(refresh_token))
    )
    if session_id is not None:
        _revoke(RefreshToken.session_id == session_id)
        db.session.commit()


def end_other_sessions(retailer_id: int, keep_session_id: str | None) -> None:
    """Signs the retailer out of every session except keep_session_id (all of them if None). The caller commits."""
    condition = RefreshToken.retailer_id == retailer_id
    if keep_session_id is not None:
        condition &= RefreshToken.session_id != keep_session_id
    _revoke(condition)


def end_all_sessions(retailer_id: int) -> None:
    """Signs the retailer out everywhere (after a password reset). The caller commits."""
    end_other_sessions(retailer_id, None)


def _revoked_tokens(session_id: str):
    return select(RefreshToken.id).where(RefreshToken.session_id == session_id, RefreshToken.revoked_at.is_not(None))


def session_revoked(session_id: str):
    """SQL for whether the session has ended, to read in the same statement as something else (extensions/jwt.py)."""
    return _revoked_tokens(session_id).exists()


def is_session_revoked(session_id: str) -> bool:
    return db.session.scalar(_revoked_tokens(session_id).limit(1)) is not None


def _issue(retailer: Retailer, session_id: str) -> dict:
    access_token = create_access_token(
        identity=str(retailer.id),
        additional_claims={
            "role": "retailer",
            "email": retailer.email,
            "retailer_code": retailer.retailer_code,
            "sid": session_id,
        },
    )
    refresh_token = secrets.token_urlsafe(32)
    refresh_expires = (utcnow() + current_app.config["REFRESH_TOKEN_EXPIRES"]).replace(microsecond=0)
    db.session.add(
        RefreshToken(
            retailer_id=retailer.id,
            session_id=session_id,
            token_hash=_digest(refresh_token),
            expires_at=refresh_expires,
        )
    )
    db.session.commit()
    return {
        "token": access_token,
        "expiresAtUtc": datetime.fromtimestamp(decode_token(access_token)["exp"], UTC),
        "refreshToken": refresh_token,
        "refreshExpiresAtUtc": refresh_expires,
    }


def _digest(token: str) -> str:
    # The token is 256 random bits, so a fast hash is enough: there is nothing to guess.
    return hashlib.sha256(token.encode()).hexdigest()


def _revoke(condition) -> None:
    db.session.execute(
        update(RefreshToken).where(condition, RefreshToken.revoked_at.is_(None)).values(revoked_at=utcnow())
    )


def _forget_expired(retailer_id: int) -> None:
    """Deletes the retailer's expired tokens, so rotation doesn't grow the table without limit."""
    db.session.execute(
        delete(RefreshToken).where(RefreshToken.retailer_id == retailer_id, RefreshToken.expires_at <= utcnow()),
        # The ORM can't compare expires_at in Python: SQLite returns it naive.
        execution_options={"synchronize_session": False},
    )
