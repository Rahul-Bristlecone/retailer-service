from retailer_service.common.base_model import BaseModel
from retailer_service.extensions.database import db


class OrderDelivery(BaseModel):
    """
    Where an order is delivered: copied from the chosen location (or the profile address) when the order is
    placed, so later edits do not change it. order_id refers to supplier.orders (no cross-schema FK); the
    supplier portal reads this table for the delivery address.
    """

    __tablename__ = "order_deliveries"

    order_id = db.Column(db.Integer, primary_key=True, autoincrement=False)
    retailer_id = db.Column(db.Integer, db.ForeignKey("retailer.retailers.id"), nullable=False, index=True)
    # NULL for the profile address, and once the location is deleted.
    location_id = db.Column(
        db.Integer, db.ForeignKey("retailer.retailer_locations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # LocationType: Profile, Warehouse or Store.
    location_type = db.Column(db.String(20), nullable=False)
    name = db.Column(db.String(120), nullable=False)
    phone = db.Column(db.String(20), nullable=False, default="")
    address = db.Column(db.String(500), nullable=False)
    city = db.Column(db.String(100), nullable=False)
    state = db.Column(db.String(100), nullable=False)
    country = db.Column(db.String(100), nullable=False)
    postal_code = db.Column(db.String(10), nullable=False)
