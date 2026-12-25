from retailer_service.common.base_model import BaseModel
from retailer_service.extensions.database import db


class LocationType:
    # The retailer's own business address from its profile. Not stored as a location; used for deliveries.
    PROFILE = "Profile"
    WAREHOUSE = "Warehouse"
    STORE = "Store"
    # What a retailer can choose for a location.
    CHOICES = (WAREHOUSE, STORE)


class RetailerLocation(BaseModel):
    """A warehouse or store that orders can be delivered to, in addition to the profile address."""

    __tablename__ = "retailer_locations"

    id = db.Column(db.Integer, primary_key=True)
    retailer_id = db.Column(db.Integer, db.ForeignKey("retailer.retailers.id"), nullable=False, index=True)
    name = db.Column(db.String(120), nullable=False)
    location_type = db.Column(db.String(20), nullable=False)
    # Contact number at the location; optional.
    phone = db.Column(db.String(20), nullable=False, default="")
    address = db.Column(db.String(500), nullable=False)
    city = db.Column(db.String(100), nullable=False)
    state = db.Column(db.String(100), nullable=False)
    country = db.Column(db.String(100), nullable=False)
    postal_code = db.Column(db.String(10), nullable=False)
    # At most one per retailer. When none is, the profile address is the default.
    is_default = db.Column(db.Boolean, nullable=False, default=False)


# Names are compared case-insensitively, so uniqueness is too.
db.Index("ux_retailer_locations_name_lower", RetailerLocation.retailer_id, db.func.lower(RetailerLocation.name), unique=True)
db.Index(
    "ux_retailer_locations_default",
    RetailerLocation.retailer_id,
    unique=True,
    postgresql_where=RetailerLocation.is_default,
    sqlite_where=RetailerLocation.is_default,
)
