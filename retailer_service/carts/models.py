from retailer_service.common.base_model import BaseModel
from retailer_service.extensions.database import db


class Cart(BaseModel):
    """One persistent cart per retailer and supplier. Prices are not stored; they are read live from the catalogue."""

    __tablename__ = "carts"
    __table_args__ = (db.UniqueConstraint("retailer_id", "supplier_id", name="uq_cart_retailer_supplier"),)

    id = db.Column(db.Integer, primary_key=True)
    retailer_id = db.Column(db.Integer, db.ForeignKey("retailer.retailers.id"), nullable=False, index=True)
    supplier_id = db.Column(db.Integer, nullable=False)

    items = db.relationship("CartItem", back_populates="cart", cascade="all, delete-orphan", order_by="CartItem.id")


class CartItem(BaseModel):
    __tablename__ = "cart_items"
    __table_args__ = (db.UniqueConstraint("cart_id", "product_id", name="uq_cart_item_product"),)

    id = db.Column(db.Integer, primary_key=True)
    cart_id = db.Column(db.Integer, db.ForeignKey("retailer.carts.id", ondelete="CASCADE"), nullable=False, index=True)
    product_id = db.Column(db.Integer, nullable=False)
    quantity = db.Column(db.Integer, nullable=False)

    cart = db.relationship("Cart", back_populates="items")
