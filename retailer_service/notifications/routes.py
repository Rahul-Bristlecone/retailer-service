from datetime import datetime

from flask import Blueprint, jsonify, request
from flask_jwt_extended import current_user, jwt_required

from retailer_service.common.clock import as_utc
from retailer_service.common.errors import ApiError
from retailer_service.notifications import service

bp = Blueprint("notifications", __name__)


@bp.get("/api/notifications")
@jwt_required()
def list_notifications():
    """{items: [{id, kind, title, message, createdAt, orderId, invoiceId, productId}], unreadCount}, newest first."""
    response = jsonify(service.feed(current_user))
    response.headers["Cache-Control"] = "no-store"  # the app asks every 30 seconds: always the current list
    return response


@bp.post("/api/notifications/read")
@jwt_required()
def mark_read():
    """{upTo}: the createdAt of the newest notification the retailer has seen. 204; the read marker never goes back.
    400 when upTo is missing, blank or not a time."""
    service.mark_read(current_user, _up_to(service.NOT_UPDATED))
    return "", 204


@bp.post("/api/notifications/clear")
@jwt_required()
def clear():
    """{upTo}: the createdAt of the newest notification the retailer has seen. 204; the list then shows only those
    newer, the cleared marker never goes back, and what is cleared is read. 400 when upTo is missing, blank or not a
    time."""
    service.clear(current_user, _up_to(service.NOT_CLEARED))
    return "", 204


def _up_to(error: tuple[str, str]) -> datetime:
    """The body's upTo, an ISO 8601 time as createdAt is written ("2026-12-07T10:15:00Z"), in UTC; one without an
    offset is UTC already. A time that has no UTC equivalent (year 1 ahead of UTC, year 9999 behind it) isn't one, and
    without one the request is a 400 with error (title, detail)."""
    body = request.get_json(silent=True)
    value = body.get("upTo") if isinstance(body, dict) else None
    if isinstance(value, str) and value.strip():
        try:
            return as_utc(datetime.fromisoformat(value.strip()))
        except (ValueError, OverflowError):
            pass
    raise ApiError(400, *error)
