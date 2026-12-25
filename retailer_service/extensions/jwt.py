from flask import g
from flask_jwt_extended import JWTManager
from sqlalchemy import select

from retailer_service.auth.models import Retailer
from retailer_service.auth.sessions import SESSION_EXPIRED, is_session_revoked, session_revoked
from retailer_service.common.errors import problem
from retailer_service.common.requests import parse_id
from retailer_service.extensions.database import db

jwt = JWTManager()


@jwt.user_lookup_loader
def _load_retailer(_header, payload):
    # Usually no query: _session_revoked has loaded the retailer into the session.
    retailer_id = parse_id(payload.get("sub"))
    retailer = db.session.get(Retailer, retailer_id) if retailer_id else None
    # A deleted account (Delete My Data) is gone: its tokens get the 401 an unknown retailer gets.
    return retailer if retailer is not None and retailer.deleted_at is None else None


@jwt.token_in_blocklist_loader
def _session_revoked(_header, payload):
    # Tokens issued before refresh tokens existed have no sid. They stay valid until they expire.
    session_id = payload.get("sid")
    if session_id is None:
        return False
    # flask-jwt-extended asks this before it looks the retailer up, in the same request. One statement answers both:
    # the retailer it loads stays in the session, where _load_retailer finds it without another query.
    retailer_id = parse_id(payload.get("sub"))
    if retailer_id:
        query = select(Retailer, session_revoked(session_id)).where(Retailer.id == retailer_id)
        row = db.session.execute(query).first()
        if row is not None:
            # The session holds what it loaded only weakly, so g keeps the retailer for the rest of the request.
            g.retailer_loaded_with_session = row[0]
            # Deleting the account deletes its refresh tokens, so no revoked one is left to find: the account's
            # deleted_at ends every session of it instead.
            return bool(row[1]) or row[0].deleted_at is not None
    # No such retailer: the session check alone (a revoked session is still a 401 "session expired").
    return is_session_revoked(session_id)


# Every token problem is a 401 (flask-jwt-extended defaults some to 422), so the client returns to sign-in.


@jwt.user_lookup_error_loader
def _retailer_not_found(_header, _payload):
    return problem(401, "Unauthorized", "Your account could not be found.")


# A missing, invalid, expired or revoked token gets the same answer. flask-jwt-extended passes the reason, or the
# token's header and payload, and this answer needs neither.
@jwt.unauthorized_loader
@jwt.invalid_token_loader
@jwt.expired_token_loader
@jwt.revoked_token_loader
def _session_expired(*_args):
    return problem(401, "Unauthorized", SESSION_EXPIRED)
