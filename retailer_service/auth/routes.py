from flask import Blueprint, Response, current_app
from flask_jwt_extended import current_user, get_jwt, jwt_required
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from retailer_service.auth import email_codes
from retailer_service.auth.email_codes import RESET, VERIFY
from retailer_service.auth.models import Retailer
from retailer_service.auth.sessions import (
    end_all_sessions,
    end_other_sessions,
    end_session,
    refresh_session,
    session_expired,
    start_session,
)
from retailer_service.auth.validation import (
    LOGO_NOT_AN_IMAGE,
    check_business_name_kept,
    check_email,
    check_password,
    read_consent,
    read_logo,
    read_profile,
)
from retailer_service.common.clock import utcnow
from retailer_service.common.errors import ApiError
from retailer_service.common.requests import json_body, text_field
from retailer_service.extensions.database import db

bp = Blueprint("auth", __name__)

_DUPLICATE_EMAIL = "An account with this email address already exists."

# The app tells these errors apart by their "code"; the texts are shown to the retailer as they are.
_VERIFY_FIRST = "Verify your email address to finish registering."
_INVALID_CODE = "The code is wrong or has expired. Check the latest email we sent, or send a new code."
_ALREADY_VERIFIED = "This email address is already verified. Sign in to continue."
_TOO_MANY_REQUESTS = "We sent a code less than a minute ago. Check your email, or try again in a minute."
_EMAIL_NOT_SENT = "We couldn't send the email just now. Please try again in a few minutes."
_CODE_NOT_SENT = "Code not sent"


def to_profile(retailer: Retailer) -> dict:
    return {
        "id": str(retailer.id),
        "retailerCode": retailer.retailer_code,
        "businessName": retailer.business_name,
        "contactPerson": retailer.contact_person,
        "email": retailer.email,
        "phone": retailer.phone,
        "address": retailer.address,
        "city": retailer.city,
        "state": retailer.state,
        "country": retailer.country,
        "postalCode": retailer.postal_code,
        "gstNumber": retailer.gst_number or "",
        "registeredOnUtc": retailer.created_at,
    }


def _hash(password: str) -> str:
    return generate_password_hash(password, method=current_app.config["PASSWORD_HASH_METHOD"])


def _find_by_email(email: str) -> Retailer | None:
    """The live account with this email. A deleted account (Delete My Data) is never found: it can't sign in, verify,
    reset its password or be replaced by a new registration, and its email holds a placeholder anyway."""
    return db.session.scalars(
        select(Retailer).where(func.lower(Retailer.email) == email.lower(), Retailer.deleted_at.is_(None))
    ).first()


@bp.post("/api/auth/register")
def register():
    title = "Registration failed"
    body = json_body()
    email = text_field(body, "email")
    password = body.get("password")
    profile = read_profile(body, title)
    check_email(email, title)
    check_password(password, title)
    logo = read_logo(body, title, current_app.config["LOGO_MAX_BYTES"])
    privacy_policy_version, marketing_opt_in = read_consent(body, title)

    retailer = _find_by_email(email)
    if retailer is not None and retailer.email_verified_at is not None:
        raise ApiError(409, title, _DUPLICATE_EMAIL)

    if retailer is None:
        retailer = Retailer(email=email, password_hash=_hash(password), **profile)
        db.session.add(retailer)
    else:
        # A registration that was never verified: this one replaces it, keeping its id and retailer code.
        retailer.email = email
        retailer.password_hash = _hash(password)
        for attribute, value in profile.items():
            setattr(retailer, attribute, value)
    retailer.logo, retailer.logo_content_type = logo if logo is not None else (None, None)
    # The consent given with this registration, which replaces a pending one's. Returned only by Export My Data.
    retailer.privacy_policy_version = privacy_policy_version
    retailer.privacy_policy_accepted_at = utcnow()
    retailer.marketing_opt_in = marketing_opt_in
    try:
        db.session.flush()
        if retailer.retailer_code is None:
            retailer.retailer_code = f"RTL-{retailer.id:06d}"
        db.session.commit()
    except IntegrityError:
        # Lost a race with another registration for the same email.
        db.session.rollback()
        raise ApiError(409, title, _DUPLICATE_EMAIL)

    # The retailer code is shown once the email is verified (verify-email), not here.
    sent = email_codes.issue_and_send(retailer, VERIFY)
    return {"email": retailer.email, "verificationEmailSent": sent}, 201


@bp.post("/api/auth/login")
def login():
    body = json_body()
    retailer = _find_by_email(text_field(body, "email"))
    password = body.get("password")
    if retailer is None or not isinstance(password, str) or not check_password_hash(retailer.password_hash, password):
        raise ApiError(401, "Sign-in failed", "Invalid email or password.")
    if retailer.email_verified_at is None:
        raise ApiError(403, "Sign-in failed", _send_verification_for_sign_in(retailer), code="email_not_verified")

    profile = to_profile(retailer)
    return {**start_session(retailer), "retailer": profile}


def _send_verification_for_sign_in(retailer: Retailer) -> str:
    """Sends a fresh verification code, unless one went out within the cooldown. Returns the 403's detail."""
    email = retailer.email
    if email_codes.recently_sent(retailer, VERIFY):
        return f"{_VERIFY_FIRST} Enter the code we sent to {email}."
    if email_codes.issue_and_send(retailer, VERIFY):
        return f"{_VERIFY_FIRST} We've sent a code to {email}."
    return f"{_VERIFY_FIRST} Use Resend Code to get a code."


@bp.post("/api/auth/verify-email")
def verify_email():
    title = "Verification failed"
    body = json_body()
    retailer = _find_by_email(text_field(body, "email"))
    if retailer is None:
        raise _invalid_code(title)
    if retailer.email_verified_at is not None:
        raise ApiError(409, title, _ALREADY_VERIFIED, code="already_verified")
    if not email_codes.check_code(retailer, VERIFY, body.get("code")):
        raise _invalid_code(title)

    retailer.email_verified_at = utcnow()
    db.session.commit()
    # Proving the email doesn't sign in: the app signs in next, with the password.
    return {"email": retailer.email, "retailerCode": retailer.retailer_code}


@bp.post("/api/auth/verify-email/resend")
def resend_verification():
    retailer = _find_by_email(_email_for_code(json_body()))
    # Unknown or already verified: nothing to send, and the answer doesn't say which.
    if retailer is not None and retailer.email_verified_at is None:
        _send_code(retailer, VERIFY)
    return "", 204


@bp.post("/api/auth/password-reset/request")
def request_password_reset():
    retailer = _find_by_email(_email_for_code(json_body()))
    # Unverified accounts may reset too: the reset code proves the email as well.
    if retailer is not None:
        _send_code(retailer, RESET)
    return "", 204


@bp.post("/api/auth/password-reset/confirm")
def confirm_password_reset():
    title = "Password not reset"
    body = json_body()
    new = body.get("newPassword")
    check_password(new, title)
    retailer = _find_by_email(text_field(body, "email"))
    if retailer is None or not email_codes.check_code(retailer, RESET, body.get("code")):
        raise _invalid_code(title)

    retailer.password_hash = _hash(new)
    # The code reached the inbox, which is all that verifying proves.
    if retailer.email_verified_at is None:
        retailer.email_verified_at = utcnow()
    # Whoever knew the old password is signed out everywhere. The app signs in next, with the new one.
    end_all_sessions(retailer.id)
    db.session.commit()
    return "", 204


def _invalid_code(title: str) -> ApiError:
    return ApiError(400, title, _INVALID_CODE, code="invalid_code")


def _email_for_code(body: dict) -> str:
    email = text_field(body, "email")
    check_email(email, _CODE_NOT_SENT)
    return email


def _send_code(retailer: Retailer, purpose: str) -> None:
    if email_codes.recently_sent(retailer, purpose):
        raise ApiError(429, _CODE_NOT_SENT, _TOO_MANY_REQUESTS, code="too_many_requests")
    if not email_codes.issue_and_send(retailer, purpose):
        raise ApiError(503, _CODE_NOT_SENT, _EMAIL_NOT_SENT, code="email_not_sent")


@bp.post("/api/auth/refresh")
def refresh():
    # No access token needed: it has usually expired by now.
    refresh_token = text_field(json_body(), "refreshToken")
    if not refresh_token:
        raise session_expired()
    return refresh_session(refresh_token)


@bp.post("/api/auth/logout")
def logout():
    # Always 204: the app signs out locally whatever happens here, and an unknown token has nothing to end.
    refresh_token = text_field(json_body(), "refreshToken")
    if refresh_token:
        end_session(refresh_token)
    return "", 204


@bp.post("/api/auth/change-password")
@jwt_required()
def change_password():
    title = "Password not changed"
    body = json_body()
    current = body.get("currentPassword")
    new = body.get("newPassword")
    if not isinstance(current, str) or not check_password_hash(current_user.password_hash, current):
        raise ApiError(400, title, "The current password is incorrect.")
    check_password(new, title)

    current_user.password_hash = _hash(new)
    # Other devices must sign in with the new password. This one stays signed in.
    end_other_sessions(current_user.id, get_jwt().get("sid"))
    db.session.commit()
    return "", 204


@bp.get("/api/retailers/me")
@jwt_required()
def get_profile():
    return to_profile(current_user)


@bp.get("/api/retailers/me/logo")
@jwt_required()
def get_logo():
    # The image itself, not JSON. The app keeps a copy for its sign-in page, so nothing in between should.
    if current_user.logo_content_type is None or not current_user.logo:
        raise ApiError(404, "Logo not found", "Your business has no logo.")
    return Response(current_user.logo, mimetype=current_user.logo_content_type, headers={"Cache-Control": "no-store"})


@bp.put("/api/retailers/me/logo")
@jwt_required()
def update_logo():
    """Replaces the logo (from Profile): {"logo": {"contentType", "data"}}, checked as registration checks it."""
    title = "Logo not saved"
    logo = read_logo(json_body(), title, current_app.config["LOGO_MAX_BYTES"])
    if logo is None:
        raise ApiError(400, title, LOGO_NOT_AN_IMAGE)
    current_user.logo, current_user.logo_content_type = logo
    db.session.commit()
    return "", 204


@bp.delete("/api/retailers/me/logo")
@jwt_required()
def delete_logo():
    """Removes the logo (from Profile); a business with none has nothing to remove, which is fine."""
    current_user.logo, current_user.logo_content_type = None, None
    db.session.commit()
    return "", 204


@bp.put("/api/retailers/me")
@jwt_required()
def update_profile():
    body = json_body()
    check_business_name_kept(body, current_user.business_name, "Profile not saved")
    for attribute, value in read_profile(body, "Profile not saved", with_business_name=False).items():
        setattr(current_user, attribute, value)
    db.session.commit()
    return to_profile(current_user)
