"""
Supplier-portal tables and views this service reads or writes.

They are created and migrated by the supplier service, so these definitions describe only the
columns used here and are never passed to create_all or Alembic. Access is limited by the grants
in sql/02_supplier_access.sql.
"""

from sqlalchemy import Boolean, Column, Date, DateTime, Integer, MetaData, Numeric, String, Table, Text

# The name used in these definitions; renamed at runtime through schema_translate_map when the
# SUPPLIER_SCHEMA setting differs.
SUPPLIER_SCHEMA = "supplier"
# The supplier side keeps the views retailers read in public, where its migrations leave them.
VIEWS_SCHEMA = "public"

metadata = MetaData(schema=SUPPLIER_SCHEMA)
views_metadata = MetaData(schema=VIEWS_SCHEMA)

cart_holds = Table(
    "cart_holds", metadata,
    Column("product_id", Integer, primary_key=True),
    Column("retailer_id", Integer, primary_key=True),
    Column("supplier_id", Integer, nullable=False),
    Column("quantity", Integer, nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
)

inventory = Table(
    "inventory", metadata,
    Column("product_id", Integer, primary_key=True),
    Column("reserved_quantity", Integer),
    Column("available_quantity", Integer),
    Column("last_updated", DateTime),
)

# Views. Retailers see suppliers, products and their ledgers only through these.

upi_payees = Table(
    "retailer_upi_payees",
    views_metadata,
    Column("retailer_id", Integer, primary_key=True),
    Column("supplier_id", Integer, primary_key=True),
    Column("upi_id", String),
    Column("upi_merchant_name", String),
)

supplier_directory = Table(
    "retailer_supplier_directory",
    views_metadata,
    Column("supplier_id", Integer, primary_key=True),
    Column("supplier_code", String),
    Column("supplier_name", String),
    Column("contact_email", String),
    Column("contact_phone", String),
    Column("city", String),
    Column("is_active", Boolean),
    # The supplier's address and GSTIN, for the invoice's From block.
    Column("address", Text),
    Column("state", String),
    Column("postal_code", String),
    Column("country", String),
    Column("gst_number", String),
)

# One row per (retailer, product): the price is the one in the price group the supplier put that
# retailer in (its default, Standard, group when it has not), so every query on this view filters by retailer_id.
products = Table(
    "retailer_products",
    views_metadata,
    Column("retailer_id", Integer, primary_key=True),
    Column("product_id", Integer, primary_key=True),
    Column("supplier_id", Integer),
    Column("product_code", String),
    Column("product_name", String),
    Column("description", Text),
    Column("category_name", String),
    Column("unit_of_measure", String),
    # NULL when the retailer's price group has no current price for the product.
    Column("price", Numeric(12, 2)),
    Column("available_qty", Integer),
    Column("reorder_level", Integer),
    Column("image_filename", String),
    # False when the product or its category is inactive, or the retailer's connection is not Active.
    Column("is_active", Boolean),
)

payment_terms = Table(
    "retailer_payment_terms",
    views_metadata,
    Column("retailer_id", Integer),
    Column("supplier_id", Integer),
    Column("payment_reminder_days", Integer),
    Column("payment_reminder_since", DateTime(timezone=True)),
)

# What the retailer owes each supplier, line by line, as the supplier's ledger counts it: the entries the supplier
# recorded (OpeningBalance, OfflineOrder, Payment; voided ones aren't here) and the retailer's online orders as their
# sent invoices (OnlineOrder). One row per (retailer, line), so every query on this view filters by retailer_id.
ledger = Table(
    "retailer_ledger",
    views_metadata,
    Column("retailer_id", Integer),
    Column("supplier_id", Integer),
    Column("kind", String),
    # The business day the supplier recorded an entry on; NULL for an online order, which has invoiced_at (naive UTC).
    Column("entry_date", Date),
    Column("invoiced_at", DateTime),
    # Always positive: a payment lowers the balance, every other line raises it.
    Column("amount", Numeric(12, 2)),
    Column("reference", String),  # bill no., cheque no., UPI reference
    Column("payment_mode", String),  # Cash, Upi, Cheque, BankTransfer, Other
    Column("collected_by", String),
    Column("invoice_id", Integer),  # an online order's invoice, or the invoice an offline order was made with
    Column("order_number", String),
    Column("invoice_number", String),
    Column("recorded_at", DateTime),  # when the supplier recorded it (an online order: invoiced_at); orders a day's lines
)

# Tables shared with the supplier service (supplier_service SupplierConnectionCode, Order, OrderItem, Invoice,
# InvoiceLine, SupplierNotification). created_at / updated_at come from the supplier service's BaseModel.

# One-time codes a supplier generates for one retailer each (supplier_service/retailers/connection_codes.py). This
# service redeems them: it may read the table and set only used_at and used_by_retailer_id. Timestamps are naive UTC.
# The supplier service issues the same digits again 30 days after it last did, so a code is the newest row with them.
connection_codes = Table(
    "supplier_connection_codes",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("supplier_id", Integer, nullable=False),
    Column("code", String(14), nullable=False),  # 6 digits (XXXX-XXXX-XXXX before supplier migration 0032)
    Column("expires_at", DateTime, nullable=False),
    # Set when the supplier generated a newer code while this one was unused; it stopped working then.
    Column("replaced_at", DateTime),
    Column("used_at", DateTime),
    Column("used_by_retailer_id", Integer),
)

orders = Table(
    "orders",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("supplier_id", Integer, nullable=False),
    Column("retailer_id", Integer, nullable=False),
    Column("product_id", Integer, nullable=False),
    Column("store_id", Integer),
    Column("order_number", String(64), nullable=False),
    Column("status", String(50), nullable=False),
    Column("order_date", DateTime, nullable=False),
    Column("ordered_qty", Integer, nullable=False),
    Column("invoiced_qty", Integer, nullable=False),
    Column("price", Numeric(12, 2), nullable=False),
    Column("total_amount", Numeric(12, 2), nullable=False),
    Column("rejection_reason", Text),
    # When the supplier rejected it (supplier migration 0037; the rejected ones from before have their updated_at). The
    # retailer's notification of the rejection is dated by it (notifications/service.py).
    Column("rejected_at", DateTime),
    Column("created_at", DateTime, nullable=False),
    Column("updated_at", DateTime, nullable=False),
)

order_items = Table(
    "order_items",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("order_id", Integer, nullable=False),
    Column("product_id", Integer, nullable=False),
    Column("quantity", Integer, nullable=False),
    Column("unit_price", Numeric(12, 2), nullable=False),
    Column("total_amount", Numeric(12, 2), nullable=False),
    Column("created_at", DateTime, nullable=False),
    Column("updated_at", DateTime, nullable=False),
)

invoices = Table(
    "invoices",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("supplier_id", Integer, nullable=False),
    Column("retailer_id", Integer, nullable=False),
    # Set for an offline retailer's invoice (the supplier's Create Invoice): it reaches the retailer already settled.
    Column("ledger_account_id", Integer),
    Column("order_id", Integer, nullable=False),
    Column("invoice_number", String(64), nullable=False),
    Column("invoice_date", DateTime, nullable=False),
    Column("status", String(30), nullable=False),
    Column("subtotal", Numeric(12, 2), nullable=False),
    # Delivery the supplier charged; GST is on subtotal + cartage, and grand_total includes both (supplier migration 0021).
    Column("cartage", Numeric(12, 2), nullable=False),
    Column("tax_amount", Numeric(12, 2), nullable=False),
    # How the GST was charged (supplier migration 0042): CGST + SGST within the supplier's state (interstate false) or
    # IGST to another (true); tax_amount is the three added up. NULL on an invoice from before, whose GST is one amount.
    Column("interstate", Boolean),
    Column("cgst_amount", Numeric(12, 2), nullable=False),
    Column("sgst_amount", Numeric(12, 2), nullable=False),
    Column("igst_amount", Numeric(12, 2), nullable=False),
    Column("grand_total", Numeric(12, 2), nullable=False),
    Column("updated_at", DateTime, nullable=False),
)

invoice_lines = Table(
    "invoice_lines",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("invoice_id", Integer, nullable=False),
    # Matches order_items.product_id; a sent invoice has no line for an order item invoiced at 0.
    Column("product_id", Integer, nullable=False),
    Column("product_code", String(64), nullable=False),
    Column("product_name", String(255), nullable=False),
    Column("ordered_quantity", Integer, nullable=False),
    Column("invoiced_quantity", Integer, nullable=False),
    Column("unit_price", Numeric(12, 2), nullable=False),
    Column("line_total", Numeric(12, 2), nullable=False),
    # The GST rate (%) the line was taxed at, its product's (supplier migration 0042); 0 on an invoice without GST,
    # NULL on an invoice from before.
    Column("gst_rate", Numeric(5, 2)),
)

# What the supplier's people are told of (supplier_service SupplierNotification, supplier migration 0037). This service
# adds the rows for an order placed and an invoice accepted, in the same transaction (notifications/service.py), and may
# do nothing else with the table: no SELECT, so no RETURNING either (implicit_returning=False). Timestamps are naive
# UTC.
supplier_notifications = Table(
    "supplier_notifications",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("supplier_id", Integer, nullable=False),
    Column("kind", String(32), nullable=False),
    # The permission a supplier user's role needs to see the row (supplier_service auth/roles.py).
    Column("audience", String(32), nullable=False),
    Column("title", String(300), nullable=False),
    Column("message", Text, nullable=False),
    Column("order_id", Integer),
    Column("invoice_id", Integer),
    Column("product_id", Integer),
    Column("actor_user_id", Integer),  # a supplier user; null for the rows this service writes
    Column("created_at", DateTime, nullable=False),
    implicit_returning=False,
)
