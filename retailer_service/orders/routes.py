from flask import Blueprint, request
from flask_jwt_extended import current_user, jwt_required

from retailer_service.common.requests import json_body, page_args
from retailer_service.orders import service
from retailer_service.statuses import OrderStatus, parse_status

bp = Blueprint("orders", __name__)


@bp.get("/api/orders")
@jwt_required()
def list_orders():
    page, page_size = page_args(default_size=20)
    return service.list_orders(
        current_user.id,
        page,
        page_size,
        status=parse_status(request.args.get("status"), OrderStatus.ALL),
        search=(request.args.get("search") or "").strip(),
        sort=request.args.get("sort") or "",
        supplier_id=request.args.get("supplierId") or None,
    )


@bp.get("/api/orders/status-counts")
@jwt_required()
def status_counts():
    return service.status_counts(current_user.id)


@bp.get("/api/orders/<order_id>")
@jwt_required()
def get_order(order_id):
    return service.get_order(current_user.id, order_id)


@bp.post("/api/orders")
@jwt_required()
def place_order():
    body = json_body()
    # No deliveryLocationId: deliver to the profile address.
    return service.place_order(current_user.id, body.get("supplierId"), body.get("deliveryLocationId")), 201


@bp.post("/api/orders/<order_id>/cancel")
@jwt_required()
def cancel_order(order_id):
    return service.cancel_order(current_user.id, order_id)
