from flask import Blueprint
from flask_jwt_extended import current_user, jwt_required

from retailer_service.carts import service
from retailer_service.common.requests import int_field, json_body
from retailer_service.connections.service import require_active_connection

bp = Blueprint("carts", __name__)


@bp.get("/api/carts")
@jwt_required()
def list_carts():
    return service.list_carts(current_user.id)


@bp.get("/api/carts/<supplier_id>")
@jwt_required()
def get_cart(supplier_id):
    return service.get_cart(current_user.id, require_active_connection(current_user.id, supplier_id))


@bp.delete("/api/carts/<supplier_id>")
@jwt_required()
def clear_cart(supplier_id):
    service.clear(current_user.id, supplier_id)
    return "", 204


@bp.post("/api/carts/<supplier_id>/items")
@jwt_required()
def add_item(supplier_id):
    supplier_id = require_active_connection(current_user.id, supplier_id)
    body = json_body()
    return service.add_item(current_user.id, supplier_id, body.get("productId"), int_field(body, "quantity"))


@bp.put("/api/carts/<supplier_id>/items/<product_id>")
@jwt_required()
def update_item(supplier_id, product_id):
    supplier_id = require_active_connection(current_user.id, supplier_id)
    return service.update_item(current_user.id, supplier_id, product_id, int_field(json_body(), "quantity"))


@bp.delete("/api/carts/<supplier_id>/items/<product_id>")
@jwt_required()
def remove_item(supplier_id, product_id):
    return service.remove_item(current_user.id, supplier_id, product_id)
