from retailer_service.common.base_model import BaseModel
from retailer_service.common.clock import utcnow
from retailer_service.extensions.database import db


class InvoiceAcceptance(BaseModel):
    """Who accepted which supplier invoice, and when. The supplier's invoices table has no column for it."""

    __tablename__ = "invoice_acceptances"

    id = db.Column(db.Integer, primary_key=True)
    invoice_id = db.Column(db.Integer, nullable=False, unique=True)
    retailer_id = db.Column(db.Integer, db.ForeignKey("retailer.retailers.id"), nullable=False, index=True)
    accepted_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
