from flask import Blueprint, jsonify, request
from flask_jwt_extended import current_user, jwt_required

from retailer_service.export import service

bp = Blueprint("export", __name__)


@bp.get("/api/retailers/me/export")
@jwt_required()
def export_my_data():
    """Export My Data (the app's Profile page): ?sections=account,orders,... or nothing for every section."""
    sections = service.parse_sections(request.args.get("sections"))
    response = jsonify(service.export(current_user, sections))
    # The retailer's personal data: nothing in between should keep a copy.
    response.headers["Cache-Control"] = "no-store"
    return response
