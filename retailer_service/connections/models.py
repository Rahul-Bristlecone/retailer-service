from retailer_service.common.base_model import BaseModel
from retailer_service.common.clock import utcnow
from retailer_service.extensions.database import db


class ConnectionStatus:
    ACTIVE = "Active"
    # Written by the supplier portal when it blocks a retailer. Only Active connections can browse and order.
    BLOCKED = "Blocked"


class SupplierConnection(BaseModel):
    """A retailer entered this supplier's code. supplier_id refers to supplier.suppliers (no cross-schema FK)."""

    __tablename__ = "supplier_connections"
    __table_args__ = (db.UniqueConstraint("retailer_id", "supplier_id", name="uq_retailer_supplier"),)

    id = db.Column(db.Integer, primary_key=True)
    retailer_id = db.Column(db.Integer, db.ForeignKey("retailer.retailers.id"), nullable=False, index=True)
    supplier_id = db.Column(db.Integer, nullable=False, index=True)
    status = db.Column(db.String(20), nullable=False, default=ConnectionStatus.ACTIVE)
    connected_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)


class ConnectionCodeFailures(BaseModel):
    """The connection codes a retailer sent that no supplier issued, counted since window_started_at (see
    connections/service.py). Six digits can be guessed, so after CONNECTION_CODE_MAX_FAILURES of them within
    CONNECTION_CODE_FAILURE_WINDOW_MINUTES, the retailer's codes are refused until the window ends. One row per
    retailer that ever sent a wrong code; the next wrong code after the window starts a new one."""

    __tablename__ = "connection_code_failures"

    retailer_id = db.Column(
        db.Integer, db.ForeignKey("retailer.retailers.id", ondelete="CASCADE"), primary_key=True, autoincrement=False
    )
    failures = db.Column(db.Integer, nullable=False)
    window_started_at = db.Column(db.DateTime(timezone=True), nullable=False)
