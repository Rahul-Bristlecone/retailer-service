"""Retailer acceptance still counts for suppliers, never for retailer billing."""
from datetime import datetime, timedelta, timezone

from retailer_service.auth.models import Retailer
from retailer_service.extensions.database import db
from tests.conftest import place_order


def test_old_trial_and_accepted_invoice_do_not_restrict_retailers(app, shop, supplier, retailer):
    order_id = int(place_order(retailer, shop, limca=1)["orderId"])
    invoice_id = supplier.generate_invoice(order_id)
    assert retailer.post(f"/api/invoices/{invoice_id}/accept").status_code == 200
    assert retailer.post(f"/api/invoices/{invoice_id}/accept").status_code == 409
    assert supplier.invoice(invoice_id).status == "Accepted"
    with app.app_context():
        account = db.session.get(Retailer, retailer.id)
        assert account.billing_started_at is None
        account.billing_started_at = datetime.now(timezone.utc) - timedelta(days=100)
        db.session.commit()
    assert retailer.get("/api/billing").status_code == 404
    assert retailer.get("/api/balances").status_code == 200
    assert place_order(retailer, shop, limca=1)["orderId"]
