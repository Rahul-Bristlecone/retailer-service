from flask import Blueprint, request
from flask_jwt_extended import current_user, jwt_required

from retailer_service.deletion import service

bp = Blueprint("deletion", __name__)


@bp.post("/api/retailers/me/delete")
@jwt_required()
def delete_my_data():
    """Delete My Data (the app's Profile page): {"password": "..."}. 204 once the account and its data are deleted."""
    body = request.get_json(silent=True)
    # No body, or one that isn't an object, has no password either: the same 400 as a missing one.
    password = body.get("password") if isinstance(body, dict) else None
    service.confirm_password(current_user, password)
    service.delete_account(current_user.id)
    return "", 204
