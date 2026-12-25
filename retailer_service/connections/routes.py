from flask import Blueprint
from flask_jwt_extended import current_user, jwt_required

from retailer_service.common.errors import ApiError
from retailer_service.common.requests import json_body, text_field
from retailer_service.connections import service

bp = Blueprint("connections", __name__)


@bp.get("/api/retailers/me/suppliers")
@jwt_required()
def list_connections():
    return service.list_connections(current_user.id)


@bp.post("/api/retailers/me/suppliers")
@jwt_required()
def connect():
    body = json_body()
    # supplierCode: what apps released before connection codes call the field. Their retailers type a connection code
    # into it now, so it still connects.
    code = text_field(body, "connectionCode") or text_field(body, "supplierCode")
    if not code:
        raise ApiError(400, "Invalid connection code", "Enter the connection code your supplier gave you.")
    return service.connect(current_user.id, code), 201
