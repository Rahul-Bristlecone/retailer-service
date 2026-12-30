"""
Stand-ins for the supplier service's tables, mirroring the columns of supplier_service's models
(Supplier, SupplierConnectionCode, Category, Product, Inventory, PriceGroup, ProductPrice, RetailerPriceGroup,
Order, OrderItem, Invoice, InvoiceLine, LedgerAccount, LedgerEntry, SupplierNotification), in the supplier schema like
the real ones. created_at / updated_at stand for the supplier BaseModel with no database defaults, so
an insert that forgets them fails here as it would against the real tables.
"""

from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from itertools import count

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
    Text,
    UniqueConstraint,
    insert,
    select,
    update,
)

metadata = MetaData(schema="supplier")

# The retailer service's table the supplier portal updates (to block or activate a retailer). Never created here.
supplier_connections = Table(
    "supplier_connections",
    MetaData(schema="retailer"),
    Column("supplier_id", Integer),
    Column("retailer_id", Integer),
    Column("status", String(20)),
)


def _audit_columns():
    return [Column("created_at", DateTime, nullable=False), Column("updated_at", DateTime, nullable=False)]


suppliers = Table(
    "suppliers",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("supplier_code", String(32), nullable=False, unique=True),
    Column("company_name", String(255), nullable=False),
    Column("contact_person", String(255), nullable=False),
    Column("email", String(255), nullable=False),
    Column("phone", String(50), nullable=False),
    Column("address", Text, nullable=False),
    Column("state", String(120), nullable=False),
    Column("city", String(120), nullable=False),
    Column("country", String(120), nullable=False),
    Column("postal_code", String(30), nullable=False),
    Column("gst_number", String(50)),
    Column("trading_currency", String(3), server_default="INR"),
    Column("upi_id", String(129)),
    Column("upi_merchant_name", String(30)),
    Column("is_active", Boolean, nullable=False),
    # NULL while the supplier's registration waits for its email to be verified; the directory view hides it then.
    Column("email_verified_at", DateTime),
    # Set when the supplier closed its business (supplier migration 0027); both views hide it from then on.
    Column("deleted_at", DateTime),
    *_audit_columns(),
)

# supplier_service SupplierConnectionCode: the one-time codes a retailer connects with.
connection_codes = Table(
    "supplier_connection_codes",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("supplier_id", Integer, ForeignKey("supplier.suppliers.id"), nullable=False),
    # Not unique: the supplier service issues the same digits again after 30 days.
    Column("code", String(14), nullable=False),
    Column("created_at", DateTime, nullable=False),
    Column("expires_at", DateTime, nullable=False),
    Column("replaced_at", DateTime),
    Column("used_at", DateTime),
    Column("used_by_retailer_id", Integer),
)

categories = Table(
    "categories",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("supplier_id", Integer, ForeignKey("supplier.suppliers.id"), nullable=False),
    Column("category_name", String(150), nullable=False),
    Column("parent_category_id", Integer, ForeignKey("supplier.categories.id")),
    Column("is_active", Boolean, nullable=False),
    *_audit_columns(),
    UniqueConstraint("supplier_id", "category_name", name="uq_supplier_category_name"),
)

products = Table(
    "products",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("supplier_id", Integer, ForeignKey("supplier.suppliers.id"), nullable=False),
    Column("product_code", String(64), nullable=False),
    Column("product_name", String(255), nullable=False),
    Column("description", Text),
    Column("category_id", Integer, ForeignKey("supplier.categories.id")),
    Column("unit_of_measure", String(64), nullable=False),
    Column("barcode", String(128), unique=True),
    Column("reorder_level", Integer, nullable=False, default=10),
    Column("is_active", Boolean, nullable=False),
    Column("image_filename", String(255)),
    *_audit_columns(),
    UniqueConstraint("supplier_id", "product_code", name="uq_supplier_product_code"),
)

cart_holds = Table(
    "cart_holds", metadata,
    Column("product_id", Integer, ForeignKey("supplier.products.id"), primary_key=True),
    Column("retailer_id", Integer, primary_key=True),
    Column("supplier_id", Integer, nullable=False),
    Column("quantity", Integer, nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
)

inventory = Table(
    "inventory",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("product_id", Integer, ForeignKey("supplier.products.id"), nullable=False, unique=True),
    Column("on_hand_quantity", Integer, nullable=False),
    Column("reserved_quantity", Integer, nullable=False),
    Column("available_quantity", Integer, nullable=False),
    Column("last_updated", DateTime),
    *_audit_columns(),
)

price_groups = Table(
    "price_groups",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("supplier_id", Integer, ForeignKey("supplier.suppliers.id"), nullable=False),
    Column("group_name", String(100), nullable=False),
    Column("description", Text),
    Column("is_active", Boolean, nullable=False),
    # The supplier's Standard group: retailers it has not assigned another group use it.
    Column("is_default", Boolean, nullable=False, default=False),
    *_audit_columns(),
)

product_prices = Table(
    "product_prices",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("price_group_id", Integer, ForeignKey("supplier.price_groups.id"), nullable=False),
    Column("product_id", Integer, ForeignKey("supplier.products.id"), nullable=False),
    Column("unit_price", Numeric(10, 2), nullable=False),
    Column("effective_from", DateTime, nullable=False),
    Column("effective_to", DateTime),
    *_audit_columns(),
    UniqueConstraint("price_group_id", "product_id", name="uq_group_product_price"),
)

retailer_price_groups = Table(
    "retailer_price_groups",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("supplier_id", Integer, ForeignKey("supplier.suppliers.id"), nullable=False),
    Column("retailer_id", Integer, nullable=False),
    Column("price_group_id", Integer, ForeignKey("supplier.price_groups.id"), nullable=False),
    *_audit_columns(),
    UniqueConstraint("supplier_id", "retailer_id", name="uq_retailer_price_group"),
)

# supplier_service LedgerAccount: a retailer the supplier keeps a ledger for. retailer_id is NULL for an offline
# retailer until the supplier links it to the retailer's account.
ledger_accounts = Table(
    "ledger_accounts",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("supplier_id", Integer, ForeignKey("supplier.suppliers.id"), nullable=False),
    Column("retailer_id", Integer),
    Column("payment_reminder_days", Integer, nullable=False, server_default="0"),
    Column("payment_reminder_since", DateTime(timezone=True)),
    Column("name", String(120)),
    *_audit_columns(),
)

orders = Table(
    "orders",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("supplier_id", Integer, ForeignKey("supplier.suppliers.id"), nullable=False),
    # NULL for an offline retailer's order (ledger_account_id) until the supplier links the retailer.
    Column("retailer_id", Integer),
    Column("ledger_account_id", Integer, ForeignKey("supplier.ledger_accounts.id")),
    Column("product_id", Integer, ForeignKey("supplier.products.id"), nullable=False),
    Column("store_id", Integer),
    Column("order_number", String(64), nullable=False),
    Column("status", String(50), nullable=False),
    Column("order_date", DateTime, nullable=False),
    Column("ordered_qty", Integer, nullable=False),
    Column("invoiced_qty", Integer, nullable=False),
    Column("price", Numeric(12, 2), nullable=False),
    Column("total_amount", Numeric(12, 2), nullable=False),
    Column("notes", Text),
    Column("invoice_number", String(64)),
    Column("rejection_reason", Text),
    Column("rejected_at", DateTime),  # set when the supplier rejects the order (supplier migration 0037)
    *_audit_columns(),
    UniqueConstraint("supplier_id", "order_number", name="uq_supplier_order_number"),
)

order_items = Table(
    "order_items",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("order_id", Integer, ForeignKey("supplier.orders.id"), nullable=False),
    Column("product_id", Integer, ForeignKey("supplier.products.id"), nullable=False),
    Column("quantity", Integer, nullable=False),
    Column("unit_price", Numeric(12, 2), nullable=False),
    Column("total_amount", Numeric(12, 2), nullable=False),
    *_audit_columns(),
)

invoices = Table(
    "invoices",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("supplier_id", Integer, ForeignKey("supplier.suppliers.id"), nullable=False),
    # An offline retailer's invoice has ledger_account_id, and retailer_id only once the supplier links the retailer.
    Column("retailer_id", Integer),
    Column("ledger_account_id", Integer, ForeignKey("supplier.ledger_accounts.id")),
    Column("order_id", Integer, ForeignKey("supplier.orders.id"), nullable=False, unique=True),
    Column("invoice_number", String(64), nullable=False, unique=True),
    Column("invoice_date", DateTime, nullable=False),
    Column("status", String(30), nullable=False),
    Column("subtotal", Numeric(12, 2), nullable=False),
    Column("cartage", Numeric(12, 2), nullable=False, default=0),
    Column("tax_amount", Numeric(12, 2), nullable=False),
    # supplier migration 0042: CGST + SGST (interstate false) or IGST (true); NULL interstate on an older invoice.
    Column("interstate", Boolean),
    Column("cgst_amount", Numeric(12, 2), nullable=False, default=0),
    Column("sgst_amount", Numeric(12, 2), nullable=False, default=0),
    Column("igst_amount", Numeric(12, 2), nullable=False, default=0),
    Column("grand_total", Numeric(12, 2), nullable=False),
    Column("notes", Text),
    *_audit_columns(),
)

invoice_lines = Table(
    "invoice_lines",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("invoice_id", Integer, ForeignKey("supplier.invoices.id"), nullable=False),
    Column("product_id", Integer, ForeignKey("supplier.products.id"), nullable=False),
    Column("product_code", String(64), nullable=False),
    Column("product_name", String(255), nullable=False),
    Column("ordered_quantity", Integer, nullable=False),
    Column("invoiced_quantity", Integer, nullable=False),
    Column("unit_price", Numeric(12, 2), nullable=False),
    Column("line_total", Numeric(12, 2), nullable=False),
    Column("gst_rate", Numeric(5, 2)),  # supplier migration 0042; NULL on an older invoice
    *_audit_columns(),
)


# supplier_service LedgerEntry: what the supplier recorded in an account (OpeningBalance, OfflineOrder, Payment).
ledger_entries = Table(
    "ledger_entries",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("account_id", Integer, ForeignKey("supplier.ledger_accounts.id"), nullable=False),
    Column("entry_type", String(20), nullable=False),
    Column("entry_date", Date, nullable=False),  # the supplier's business day
    Column("amount", Numeric(12, 2), nullable=False),
    Column("reference", String(64)),
    Column("payment_mode", String(20)),
    Column("collected_by", String(120)),
    Column("notes", Text),
    Column("voided_at", DateTime),
    Column("void_reason", Text),
    Column("invoice_id", Integer, ForeignKey("supplier.invoices.id"), unique=True),
    *_audit_columns(),
)

# supplier_service SupplierNotification: what the supplier's users are told of. This service adds the rows for a new
# order and an accepted invoice. The serial id gives PostgreSQL the sequence 02_supplier_access.sql grants.
supplier_notifications = Table(
    "supplier_notifications",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("supplier_id", Integer, ForeignKey("supplier.suppliers.id"), nullable=False),
    Column("kind", String(32), nullable=False),
    Column("audience", String(32), nullable=False),
    Column("title", String(300), nullable=False),
    Column("message", Text, nullable=False),
    Column("order_id", Integer, ForeignKey("supplier.orders.id")),
    Column("invoice_id", Integer, ForeignKey("supplier.invoices.id")),
    Column("product_id", Integer, ForeignKey("supplier.products.id")),
    Column("actor_user_id", Integer),
    Column("created_at", DateTime, nullable=False),
)


def _now():
    return datetime.now(UTC).replace(tzinfo=None)


class SupplierPortal:
    """Does what the supplier service would: adds suppliers and products, moves orders, issues invoices."""

    def __init__(self, engine):
        self.engine = engine
        self._invoice_numbers = count(1)
        self._code_numbers = count(1)
        self._default_group = {}

    def _insert(self, table, **values) -> int:
        now = _now()
        audit = {"created_at": now, "updated_at": now} if "created_at" in table.c else {}
        with self.engine.begin() as conn:
            return conn.execute(insert(table).values(**{**audit, **values}).returning(table.c[next(iter(table.primary_key)).name])).scalar_one()

    def _update(self, table, key, **values):
        with self.engine.begin() as conn:
            conn.execute(update(table).where(next(iter(table.primary_key)) == key).values(**values))

    def add_supplier(
        self, code, name, *, active=True, verified=True, email=None, phone="+91 20 5555 0100", city="Pune", gst_number="27AABCA1234B1Z2",
        groups=("Standard",), upi_id=None, upi_merchant_name=None,
    ) -> int:
        """Adds a supplier with one active price group per name in groups (the first is the default).

        verified=False leaves it waiting for its email to be verified, as a new registration does."""
        supplier_id = self._insert(
            suppliers,
            supplier_code=code,
            company_name=name,
            contact_person="Sales Desk",
            email=email or f"sales@{code.lower()}.example",
            phone=phone,
            address="1 Market Road",
            state="Maharashtra",
            city=city,
            country="India",
            postal_code="411001",
            gst_number=gst_number,
            upi_id=upi_id,
            upi_merchant_name=upi_merchant_name,
            is_active=active,
            email_verified_at=_now() if verified else None,
        )
        for index, group_name in enumerate(groups):
            self.add_price_group(supplier_id, group_name, default=index == 0)
        return supplier_id

    def generate_connection_code(self, supplier_id, *, expires_in=timedelta(hours=24), code=None) -> str:
        """What the supplier's Generate code does: a new one-time code, and its previous unused one replaced.

        The codes are 6 digits like the real ones (100001, 100002, ...), different on every call unless `code` gives
        the digits, as the supplier service does once 30 days have passed."""
        now = _now()
        code = code or f"{100_000 + next(self._code_numbers)}"
        with self.engine.begin() as conn:
            conn.execute(
                update(connection_codes)
                .where(
                    connection_codes.c.supplier_id == supplier_id,
                    connection_codes.c.used_at.is_(None),
                    connection_codes.c.replaced_at.is_(None),
                )
                .values(replaced_at=now)
            )
            conn.execute(
                insert(connection_codes).values(
                    supplier_id=supplier_id, code=code, created_at=now, expires_at=now + expires_in
                )
            )
        return code

    def connection_code(self, code):
        """The code's newest row: who used it and when (used_by_retailer_id, used_at), or None for a code never issued."""
        with self.engine.connect() as conn:
            return conn.execute(
                select(connection_codes).where(connection_codes.c.code == code).order_by(connection_codes.c.id.desc())
            ).first()

    def add_price_group(self, supplier_id, name, *, active=True, default=False) -> int:
        """add_product prices products in the default group, or in the supplier's first group if none is."""
        group_id = self._insert(price_groups, supplier_id=supplier_id, group_name=name, is_active=active, is_default=default)
        if default:
            self._default_group[supplier_id] = group_id
        else:
            self._default_group.setdefault(supplier_id, group_id)
        return group_id

    def default_price_group(self, supplier_id) -> int:
        return self._default_group[supplier_id]

    def add_product(self, supplier_id, code, name, price, *, stock=100, category=None, description="", active=True, image=None) -> int:
        """price=None leaves the product unpriced in the default price group; stock=None gives it no inventory row."""
        category_id = None
        if category:
            with self.engine.connect() as conn:
                category_id = conn.scalar(
                    select(categories.c.id).where(categories.c.supplier_id == supplier_id, categories.c.category_name == category)
                )
            category_id = category_id or self._insert(
                categories, supplier_id=supplier_id, category_name=category, is_active=True
            )
        product_id = self._insert(
            products,
            supplier_id=supplier_id,
            product_code=code,
            product_name=name,
            description=description,
            category_id=category_id,
            unit_of_measure="pcs",
            is_active=active,
            image_filename=image,
        )
        if stock is not None:
            self._insert(
                inventory,
                product_id=product_id,
                on_hand_quantity=stock,
                reserved_quantity=0,
                available_quantity=stock,
            )
        if price is not None:
            self.set_price(self._default_group[supplier_id], product_id, price)
        return product_id

    def set_price(self, price_group_id, product_id, price, *, effective_from=None, effective_to=None):
        """Prices a product in a group, in effect from 30 days ago unless told otherwise."""
        price = Decimal(str(price))
        effective_from = effective_from or _now() - timedelta(days=30)
        with self.engine.connect() as conn:
            existing = conn.scalar(
                select(product_prices.c.id).where(
                    product_prices.c.price_group_id == price_group_id, product_prices.c.product_id == product_id
                )
            )
        if existing:
            self._update(
                product_prices, existing, unit_price=price, effective_from=effective_from, effective_to=effective_to, updated_at=_now()
            )
        else:
            self._insert(
                product_prices,
                price_group_id=price_group_id,
                product_id=product_id,
                unit_price=price,
                effective_from=effective_from,
                effective_to=effective_to,
            )

    def set_product(self, product_id, *, active=None, stock=...):
        if active is not None:
            self._update(products, product_id, is_active=active, updated_at=_now())
        if stock is not ...:
            with self.engine.begin() as conn:
                conn.execute(
                    update(inventory)
                    .where(inventory.c.product_id == product_id)
                    .values(on_hand_quantity=stock, available_quantity=stock, updated_at=_now())
                )

    def set_retailer(self, supplier_id, retailer_id, *, status=None, price_group_id=None):
        """
        What the supplier portal does to a retailer: block or activate its connection (the status
        lives in the retailer service's supplier_connections), or assign it a price group.
        """
        if status is not None:
            with self.engine.begin() as conn:
                conn.execute(
                    update(supplier_connections)
                    .where(supplier_connections.c.supplier_id == supplier_id, supplier_connections.c.retailer_id == retailer_id)
                    .values(status=status)
                )
        if price_group_id is not None:
            with self.engine.connect() as conn:
                existing = conn.scalar(
                    select(retailer_price_groups.c.id).where(
                        retailer_price_groups.c.supplier_id == supplier_id,
                        retailer_price_groups.c.retailer_id == retailer_id,
                    )
                )
            if existing:
                self._update(retailer_price_groups, existing, price_group_id=price_group_id, updated_at=_now())
            else:
                self._insert(
                    retailer_price_groups, supplier_id=supplier_id, retailer_id=retailer_id, price_group_id=price_group_id
                )

    def set_order_status(self, order_id, status, *, reason=None):
        """Moves the order to the status; Supplier Reject also records when (rejected_at), as rejecting does."""
        now = _now()
        rejected = {"rejected_at": now} if status == "Supplier Reject" else {}
        self._update(orders, order_id, status=status, rejection_reason=reason, updated_at=now, **rejected)

    def generate_invoice(
        self,
        order_id,
        *,
        invoiced=None,
        prices=None,
        added=None,
        tax_rate="0.18",
        status="Invoice Sent",
        cartage="0",
        interstate=None,
        gst_rates=None,
    ) -> int:
        """
        Invoices every order item, or the quantities in `invoiced` (by product id; more than ordered is over-shipping)
        at the prices in `prices` (by product id; else the ordered price), plus the products in `added`
        ({product id: (quantity, unit price)}) the retailer did not order, and marks the order Invoice Sent. Like the
        supplier service, a sent invoice has no line for an item invoiced at 0; a draft keeps it.

        With `interstate` None the invoice is one from before supplier migration 0042: GST at `tax_rate` on the goods
        and cartage, one amount, no rates on the lines. With `interstate` True or False it is charged as supplier
        service charges it now (invoices/gst.py): each line at its product's rate (`gst_rates` by product id, else 18;
        0 for every line when `tax_rate` is "0"), the cartage at the highest rate, per rate IGST or CGST + SGST (each on
        half the rate), rounded half up.
        """
        invoiced = invoiced or {}
        prices = {product_id: Decimal(str(price)) for product_id, price in (prices or {}).items()}
        added = added or {}
        with self.engine.connect() as conn:
            order = conn.execute(select(orders).where(orders.c.id == order_id)).one()
            items = conn.execute(
                select(order_items, products.c.product_code, products.c.product_name)
                .join(products, products.c.id == order_items.c.product_id)
                .where(order_items.c.order_id == order_id)
                .order_by(order_items.c.id)
            ).all()
            extras = {
                row.id: row
                for row in conn.execute(select(products).where(products.c.id.in_(list(added)))).all()
            }

        lines = [
            {
                "product_id": item.product_id,
                "product_code": item.product_code,
                "product_name": item.product_name,
                "ordered_quantity": item.quantity,
                "invoiced_quantity": invoiced.get(item.product_id, item.quantity),
                "unit_price": prices.get(item.product_id, item.unit_price),
                "line_total": prices.get(item.product_id, item.unit_price) * invoiced.get(item.product_id, item.quantity),
            }
            for item in items
            if invoiced.get(item.product_id, item.quantity) or status == "Draft"
        ] + [
            {
                "product_id": product_id,
                "product_code": extras[product_id].product_code,
                "product_name": extras[product_id].product_name,
                "ordered_quantity": 0,
                "invoiced_quantity": quantity,
                "unit_price": Decimal(str(price)),
                "line_total": Decimal(str(price)) * quantity,
            }
            for product_id, (quantity, price) in added.items()
        ]
        subtotal = sum(line["line_total"] for line in lines)
        cartage = Decimal(str(cartage))
        split = {}
        if interstate is None:
            # As supplier_service invoice_totals did before 0042: GST on the goods and the cartage.
            tax = ((subtotal + cartage) * Decimal(tax_rate)).quantize(Decimal("0.01"))
        else:
            charged = Decimal(tax_rate) != 0
            for line in lines:
                line["gst_rate"] = Decimal(str((gst_rates or {}).get(line["product_id"], 18))) if charged else Decimal(0)
            cgst, sgst, igst = _gst_amounts(lines, cartage, interstate)
            split = {"interstate": interstate, "cgst_amount": cgst, "sgst_amount": sgst, "igst_amount": igst}
            tax = cgst + sgst + igst
        invoice_id = self._insert(
            invoices,
            supplier_id=order.supplier_id,
            retailer_id=order.retailer_id,
            order_id=order_id,
            invoice_number=f"INV-{next(self._invoice_numbers):06d}",
            invoice_date=_now(),
            status=status,
            subtotal=subtotal,
            cartage=cartage,
            tax_amount=tax,
            grand_total=subtotal + cartage + tax,
            **split,
        )
        for line in lines:
            self._insert(invoice_lines, invoice_id=invoice_id, **line)
        if status == "Invoice Sent":
            self.set_order_status(order_id, "Invoice Sent")
        return invoice_id

    def order(self, order_id):
        with self.engine.connect() as conn:
            return conn.execute(select(orders).where(orders.c.id == order_id)).one()

    def order_items(self, order_id):
        with self.engine.connect() as conn:
            return conn.execute(select(order_items).where(order_items.c.order_id == order_id).order_by(order_items.c.id)).all()

    def invoice(self, invoice_id):
        with self.engine.connect() as conn:
            return conn.execute(select(invoices).where(invoices.c.id == invoice_id)).one()

    # -- the ledger (supplier_service ledger/): what retailers owe -------------------------------------------------

    def ledger_account(self, supplier_id, retailer_id=None, *, name=None) -> int:
        """The supplier's ledger account for a connected retailer (the supplier service makes one the first time it is
        needed), or a new one for an offline retailer (retailer_id None)."""
        if retailer_id is not None:
            with self.engine.connect() as conn:
                existing = conn.scalar(
                    select(ledger_accounts.c.id).where(
                        ledger_accounts.c.supplier_id == supplier_id, ledger_accounts.c.retailer_id == retailer_id
                    )
                )
            if existing:
                return existing
        return self._insert(ledger_accounts, supplier_id=supplier_id, retailer_id=retailer_id, name=name)

    def record(self, account_id, kind, amount, day, *, voided=False, recorded_at=None, **fields) -> int:
        """Records an entry on business day `day`: OpeningBalance, OfflineOrder (reference: its bill number) or Payment
        (payment_mode, reference, collected_by, notes). recorded_at: when it was recorded (naive UTC), now unless given."""
        values = {
            "account_id": account_id, "entry_type": kind, "entry_date": day, "amount": Decimal(str(amount)), **fields,
        }
        if voided:
            values.update(voided_at=_now(), void_reason="Entered twice")
        if recorded_at is not None:
            values["created_at"] = recorded_at
        return self._insert(ledger_entries, **values)

    def offline_invoice(self, account_id, product_id, quantity, price, day) -> int:
        """What Create Invoice does for an offline retailer: an order and its invoice (Issued, GST at 18%) for the
        account, and an OfflineOrder entry for the invoice's total. Returns the invoice id."""
        with self.engine.connect() as conn:
            account = conn.execute(select(ledger_accounts).where(ledger_accounts.c.id == account_id)).one()
            code, name = conn.execute(
                select(products.c.product_code, products.c.product_name).where(products.c.id == product_id)
            ).one()
        price = Decimal(str(price))
        subtotal = price * quantity
        tax = (subtotal * Decimal("0.18")).quantize(Decimal("0.01"))
        number = next(self._invoice_numbers)
        order_id = self._insert(
            orders, supplier_id=account.supplier_id, retailer_id=account.retailer_id, ledger_account_id=account_id,
            product_id=product_id, order_number=f"ORD-{900_000 + number:06d}", status="Invoice Sent",
            order_date=_now(), ordered_qty=quantity, invoiced_qty=quantity, price=price, total_amount=subtotal,
        )
        invoice_id = self._insert(
            invoices, supplier_id=account.supplier_id, retailer_id=account.retailer_id, ledger_account_id=account_id,
            order_id=order_id, invoice_number=f"INV-{number:06d}", invoice_date=_now(), status="Issued",
            subtotal=subtotal, cartage=Decimal("0"), tax_amount=tax, grand_total=subtotal + tax,
        )
        self._insert(
            invoice_lines, invoice_id=invoice_id, product_id=product_id, product_code=code, product_name=name,
            ordered_quantity=quantity, invoiced_quantity=quantity, unit_price=price, line_total=subtotal,
        )
        self.record(account_id, "OfflineOrder", subtotal + tax, day, invoice_id=invoice_id)
        return invoice_id

    def link(self, account_id, retailer_id):
        """Link to Online Retailer: the offline account, its orders and its invoices become the retailer's."""
        with self.engine.begin() as conn:
            conn.execute(update(ledger_accounts).where(ledger_accounts.c.id == account_id).values(retailer_id=retailer_id))
            for table in (orders, invoices):
                conn.execute(update(table).where(table.c.ledger_account_id == account_id).values(retailer_id=retailer_id))

    def set_invoice(self, invoice_id, **values):
        """Changes a stored invoice, e.g. invoice_date= (naive UTC) or status=."""
        self._update(invoices, invoice_id, **values)

    def set_order(self, order_id, **values):
        """Changes a stored order, e.g. rejected_at= (naive UTC)."""
        self._update(orders, order_id, **values)

    def notifications(self, supplier_id):
        """What the supplier's users are told of (the rows this service adds), oldest first."""
        with self.engine.connect() as conn:
            return conn.execute(
                select(supplier_notifications)
                .where(supplier_notifications.c.supplier_id == supplier_id)
                .order_by(supplier_notifications.c.id)
            ).all()

def _gst_amounts(lines, cartage, interstate):
    """(CGST, SGST, IGST) as supplier_service invoices/gst.py:gst_amounts works them out: what is taxed at each rate
    added up, the cartage with the highest rate, then per rate IGST at the rate or CGST and SGST each at half of it,
    rounded half up to the paisa."""
    taxed = {}
    for line in lines:
        if line["line_total"] and line["gst_rate"]:
            taxed[line["gst_rate"]] = taxed.get(line["gst_rate"], Decimal(0)) + line["line_total"]
    if cartage and taxed:
        taxed[max(taxed)] += cartage
    cgst = sgst = igst = Decimal(0)
    for rate, taxable in taxed.items():
        if interstate:
            igst += (taxable * rate / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        else:
            half = (taxable * rate / 200).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            cgst += half
            sgst += half
    return cgst, sgst, igst
