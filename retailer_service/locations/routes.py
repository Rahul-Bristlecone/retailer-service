from flask import Blueprint
from flask_jwt_extended import current_user, jwt_required

from retailer_service.common.requests import json_body
from retailer_service.locations import service

bp = Blueprint("locations", __name__)


@bp.get("/api/retailers/me/locations")
@jwt_required()
def list_locations():
    return service.list_locations(current_user.id)


@bp.post("/api/retailers/me/locations")
@jwt_required()
def create_location():
    return service.create_location(current_user.id, json_body()), 201


@bp.put("/api/retailers/me/locations/<location_id>")
@jwt_required()
def update_location(location_id):
    return service.update_location(current_user.id, location_id, json_body())


@bp.delete("/api/retailers/me/locations/<location_id>")
@jwt_required()
def delete_location(location_id):
    service.delete_location(current_user.id, location_id)
    return "", 204


@bp.put("/api/retailers/me/default-location")
@jwt_required()
def set_default_location():
    """{"locationId": "12"} makes that location the default; no locationId makes it the profile address."""
    return service.set_default(current_user.id, json_body().get("locationId"))
