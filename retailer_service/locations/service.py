from sqlalchemy import func, select, update

from retailer_service.auth.models import Retailer
from retailer_service.auth.validation import ADDRESS_FIELDS, check_address, check_phone, read_text_fields
from retailer_service.common.errors import ApiError
from retailer_service.common.requests import parse_id, text_field
from retailer_service.extensions.database import db
from retailer_service.locations.models import LocationType, RetailerLocation

_LOCATION_FIELDS = (
    ("name", "name", "Location name", 120),
    ("phone", "phone", "Phone number", 20),
    *ADDRESS_FIELDS,
)

_SAVE_FAILED = "Location not saved"


def to_location(location: RetailerLocation) -> dict:
    return {
        "locationId": str(location.id),
        "name": location.name,
        "type": location.location_type,
        "phone": location.phone,
        "address": location.address,
        "city": location.city,
        "state": location.state,
        "country": location.country,
        "postalCode": location.postal_code,
        "isDefault": location.is_default,
    }


def list_locations(retailer_id: int) -> list[dict]:
    locations = db.session.scalars(
        select(RetailerLocation)
        .where(RetailerLocation.retailer_id == retailer_id)
        .order_by(func.lower(RetailerLocation.name), RetailerLocation.id)
    ).all()
    return [to_location(location) for location in locations]


def find_location(retailer_id: int, location_id_text, for_update: bool = False) -> RetailerLocation | None:
    location_id = parse_id(location_id_text)
    if not location_id:
        return None
    query = select(RetailerLocation).where(RetailerLocation.id == location_id, RetailerLocation.retailer_id == retailer_id)
    return db.session.scalars(query.with_for_update() if for_update else query).first()


def create_location(retailer_id: int, body: dict) -> dict:
    values = _read(body)
    _lock_locations(retailer_id)
    _check_name_is_free(retailer_id, values["name"])
    make_default = body.get("isDefault") is True
    if make_default:
        _clear_default(retailer_id)

    location = RetailerLocation(retailer_id=retailer_id, is_default=make_default, **values)
    db.session.add(location)
    db.session.commit()
    return to_location(location)


def update_location(retailer_id: int, location_id_text, body: dict) -> dict:
    """isDefault true makes the location the default, false hands the default back to the profile address, absent keeps it."""
    values = _read(body)
    _lock_locations(retailer_id)
    location = _require_location(retailer_id, location_id_text)
    _check_name_is_free(retailer_id, values["name"], except_id=location.id)
    for attribute, value in values.items():
        setattr(location, attribute, value)

    is_default = body.get("isDefault")
    if is_default is True and not location.is_default:
        _clear_default(retailer_id)
        location.is_default = True
    elif is_default is False:
        location.is_default = False
    db.session.commit()
    return to_location(location)


def delete_location(retailer_id: int, location_id_text) -> None:
    """Orders keep the address they were delivered to. Deleting the default makes the profile address the default."""
    db.session.delete(_require_location(retailer_id, location_id_text))
    db.session.commit()


def set_default(retailer_id: int, location_id_text) -> list[dict]:
    """Makes the location the default delivery location; no location makes it the profile address again."""
    _lock_locations(retailer_id)
    location = None if location_id_text is None else _require_location(retailer_id, location_id_text)
    _clear_default(retailer_id)
    if location is not None:
        location.is_default = True
    db.session.commit()
    return list_locations(retailer_id)


def _read(body: dict) -> dict:
    values = read_text_fields(body, _LOCATION_FIELDS, _SAVE_FAILED, optional=("phone",))
    requested_type = text_field(body, "type").lower()
    values["location_type"] = next((t for t in LocationType.CHOICES if t.lower() == requested_type), None)
    if values["location_type"] is None:
        raise ApiError(400, _SAVE_FAILED, "Choose whether the location is a Warehouse or a Store.")
    if values["phone"]:
        check_phone(values["phone"], _SAVE_FAILED)
    check_address(values, _SAVE_FAILED)
    return values


def _require_location(retailer_id: int, location_id_text) -> RetailerLocation:
    location = find_location(retailer_id, location_id_text)
    if location is None:
        raise ApiError(404, "Location not found", "The location could not be found.")
    return location


def _lock_locations(retailer_id: int) -> None:
    """Locks the retailer row, so concurrent changes to its locations cannot both pass the name and default checks."""
    db.session.execute(select(Retailer.id).where(Retailer.id == retailer_id).with_for_update())


def _check_name_is_free(retailer_id: int, name: str, except_id: int | None = None) -> None:
    # Both sides lowered by the database, as the unique index on lower(name) lowers them: Python's lower() and the
    # database's can differ outside A to Z (SQLite's, or PostgreSQL's under the C collation, leave É as it is), and a
    # name this check let through would then fail on the index, a 500 rather than this 409.
    query = select(RetailerLocation.id).where(
        RetailerLocation.retailer_id == retailer_id,
        func.lower(RetailerLocation.name) == func.lower(name),
    )
    if except_id is not None:
        query = query.where(RetailerLocation.id != except_id)
    if db.session.scalar(query) is not None:
        raise ApiError(409, _SAVE_FAILED, f"You already have a location named '{name}'.")


def _clear_default(retailer_id: int) -> None:
    # Its own statement, run before a new default is set, so the one-default-per-retailer index never sees two.
    db.session.execute(
        update(RetailerLocation)
        .where(RetailerLocation.retailer_id == retailer_id, RetailerLocation.is_default.is_(True))
        .values(is_default=False)
    )
