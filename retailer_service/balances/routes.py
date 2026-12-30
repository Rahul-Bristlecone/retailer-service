from flask import Blueprint
from flask_jwt_extended import current_user, jwt_required

from retailer_service.balances import service
from retailer_service.common.requests import query_date

bp = Blueprint("balances", __name__)


@bp.get("/api/balances")
@jwt_required()
def list_balances():
    """What the retailer owes each supplier it is connected to (Balances in the app)."""
    return service.list_balances(current_user.id)


@bp.get("/api/balances/<supplier_id>/upi")
@jwt_required()
def payment_qr(supplier_id):
    return service.payment_qr(current_user.id, supplier_id), 200, {"Cache-Control": "no-store"}


@bp.get("/api/balances/<supplier_id>")
@jwt_required()
def get_statement(supplier_id):
    """The retailer's orders and payments with one supplier, and what they come to: the whole history, or from..to
    (either may be left out)."""
    return service.statement(current_user.id, supplier_id, query_date("from"), query_date("to"))
