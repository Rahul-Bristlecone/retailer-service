from flask import Blueprint, request
from flask_jwt_extended import current_user, jwt_required

from retailer_service.common.requests import page_args
from retailer_service.invoices import service
from retailer_service.statuses import InvoiceStatus, parse_status

bp = Blueprint("invoices", __name__)


@bp.get("/api/invoices")
@jwt_required()
def list_invoices():
    page, page_size = page_args(default_size=20)
    status = parse_status(request.args.get("status"), InvoiceStatus.ALL)
    return service.list_invoices(current_user.id, page, page_size, status)


@bp.get("/api/invoices/<invoice_id>")
@jwt_required()
def get_invoice(invoice_id):
    return service.get_invoice(current_user.id, invoice_id)


@bp.post("/api/invoices/<invoice_id>/accept")
@jwt_required()
def accept_invoice(invoice_id):
    return service.accept_invoice(current_user.id, invoice_id)
