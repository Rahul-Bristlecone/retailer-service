-- What the retailer service may see and change in the supplier service's tables.
--
-- The supplier service keeps its tables in the supplier schema, and these three views in public. Run this as their owner
-- (the supplier service's database user), after 01_retailer_schema.sql and after supplier
-- migrations that touch these tables:
--   psql "$SUPPLIER_DATABASE_URL" -f sql/02_supplier_access.sql
--
-- The view reads retailer.supplier_connections, so the retailer migration must have run first.
--
-- retailer_svc gets no access to the suppliers, products, categories, inventory, price or ledger tables
-- themselves. It reads suppliers, products and the ledger only through the three views below,
-- which run with the view owner's rights. Beyond them it may place and cancel orders, accept
-- invoices, redeem connection codes, and add notifications for suppliers. Changing a view's columns needs DROP VIEW first
-- (CREATE OR REPLACE can only add).

GRANT USAGE ON SCHEMA public, supplier TO retailer_svc;

-- Suppliers as retailers see them: contact details, the supplier code (its ID on orders and
-- invoices; a retailer connects with a one-time connection code instead), and what a tax invoice
-- prints for the supplier (its address and GSTIN). Only verified suppliers: a registration whose email isn't verified yet
-- isn't a supplier yet (supplier migration 0015). A supplier closed with Delete My Data stays, because
-- retailers' orders and invoices name it as the seller through this view, but inactive and without
-- contact details: its email and phone are NULL here (supplier migration 0027). The casts keep the
-- columns' types. Columns are only ever appended: CREATE OR REPLACE cannot reorder or retype them.
CREATE OR REPLACE VIEW public.retailer_supplier_directory AS
SELECT s.id           AS supplier_id,
       s.supplier_code AS supplier_code,
       s.company_name AS supplier_name,
       CAST(CASE WHEN s.deleted_at IS NULL THEN s.email END AS VARCHAR(255)) AS contact_email,
       CAST(CASE WHEN s.deleted_at IS NULL THEN s.phone END AS VARCHAR(50))  AS contact_phone,
       s.city         AS city,
       s.is_active    AS is_active,
       s.address      AS address,
       s.state        AS state,
       s.postal_code  AS postal_code,
       s.country      AS country,
       s.gst_number   AS gst_number,
       s.trading_currency AS trading_currency
FROM supplier.suppliers s
WHERE s.email_verified_at IS NOT NULL;

-- Products as one retailer sees them: one row per (retailer, product), for each supplier the
-- retailer is connected to (retailer.supplier_connections, so run this after the retailer
-- migration). Keep both views and the grants identical to the supplier service's
-- supplier_service/retailers/shared_views.py, which its `flask db upgrade` applies (a test there compares them).
-- The price is the one in effect today (effective_to is a date, inclusive) in the price group the
-- supplier assigned the retailer in retailer_price_groups, or in the supplier's default (Standard)
-- group when it has not. A product with no current price there has a NULL price and is hidden.
-- Stock is the supplier's available quantity, and a product with no inventory row counts as out
-- of stock. is_active is false unless the connection's status is Active (the supplier portal sets
-- Blocked). A supplier closed with Delete My Data has no rows (supplier migration 0027). Always filter
-- this view by retailer_id.
CREATE OR REPLACE VIEW public.retailer_products AS
SELECT sc.retailer_id    AS retailer_id,
       p.id              AS product_id,
       p.supplier_id     AS supplier_id,
       p.product_code    AS product_code,
       p.product_name    AS product_name,
       p.description     AS description,
       c.category_name   AS category_name,
       p.unit_of_measure AS unit_of_measure,
       pp.unit_price     AS price,
       COALESCE(i.available_quantity, 0) AS available_qty,
       p.image_filename  AS image_filename,
       (p.is_active AND COALESCE(c.is_active, TRUE) AND sc.status = 'Active') AS is_active,
       p.reorder_level AS reorder_level
FROM retailer.supplier_connections sc
JOIN supplier.suppliers s ON s.id = sc.supplier_id
JOIN supplier.products p ON p.supplier_id = sc.supplier_id
LEFT JOIN supplier.retailer_price_groups rpg
       ON rpg.supplier_id = sc.supplier_id AND rpg.retailer_id = sc.retailer_id
LEFT JOIN supplier.categories c ON c.id = p.category_id
LEFT JOIN supplier.inventory i ON i.product_id = p.id
LEFT JOIN supplier.product_prices pp
       ON pp.price_group_id = COALESCE(
              rpg.price_group_id,
              (SELECT g.id FROM supplier.price_groups g
               WHERE g.supplier_id = sc.supplier_id AND g.is_default LIMIT 1))
      AND pp.product_id = p.id
      AND pp.effective_from <= (now() AT TIME ZONE 'UTC')
      AND (pp.effective_to IS NULL OR pp.effective_to >= date_trunc('day', (now() AT TIME ZONE 'UTC')))
WHERE s.deleted_at IS NULL;

-- What a retailer owes each supplier, line by line, as the supplier's ledger counts it (Balances in the Retailer
-- Portal): one row per (retailer, line), so always filter by retailer_id. The entries the supplier recorded in an
-- account linked to the retailer (opening balances, offline orders, payments; voided ones left out), and the
-- retailer's online orders as their sent invoices (not drafts, and not offline invoices, which count through their
-- entry). entry_date is the business day an entry was recorded on; an online order has invoiced_at (UTC) instead. The
-- supplier's notes and void reasons aren't here.
CREATE OR REPLACE VIEW public.retailer_ledger AS
SELECT a.retailer_id     AS retailer_id,
       a.supplier_id     AS supplier_id,
       e.entry_type      AS kind,
       e.entry_date      AS entry_date,
       CAST(NULL AS TIMESTAMP) AS invoiced_at,
       e.amount          AS amount,
       e.reference       AS reference,
       e.payment_mode    AS payment_mode,
       e.collected_by    AS collected_by,
       e.invoice_id      AS invoice_id,
       o.order_number    AS order_number,
       i.invoice_number  AS invoice_number,
       e.created_at      AS recorded_at
FROM supplier.ledger_entries e
JOIN supplier.ledger_accounts a ON a.id = e.account_id
LEFT JOIN supplier.invoices i ON i.id = e.invoice_id
LEFT JOIN supplier.orders o ON o.id = i.order_id
WHERE a.retailer_id IS NOT NULL AND e.voided_at IS NULL
UNION ALL
SELECT i.retailer_id     AS retailer_id,
       i.supplier_id     AS supplier_id,
       'OnlineOrder'     AS kind,
       CAST(NULL AS DATE) AS entry_date,
       i.invoice_date    AS invoiced_at,
       i.grand_total     AS amount,
       CAST(NULL AS VARCHAR(64))  AS reference,
       CAST(NULL AS VARCHAR(20))  AS payment_mode,
       CAST(NULL AS VARCHAR(120)) AS collected_by,
       i.id              AS invoice_id,
       o.order_number    AS order_number,
       i.invoice_number  AS invoice_number,
       i.invoice_date    AS recorded_at
FROM supplier.invoices i
JOIN supplier.orders o ON o.id = i.order_id
WHERE i.retailer_id IS NOT NULL AND i.ledger_account_id IS NULL AND i.status <> 'Draft';

CREATE OR REPLACE VIEW public.retailer_payment_terms AS
SELECT retailer_id, supplier_id, payment_reminder_days, payment_reminder_since
FROM supplier.ledger_accounts
WHERE retailer_id IS NOT NULL AND payment_reminder_days > 0;

CREATE OR REPLACE VIEW public.retailer_upi_payees AS
SELECT sc.retailer_id, sc.supplier_id, s.upi_id, s.upi_merchant_name
FROM retailer.supplier_connections sc
JOIN supplier.suppliers s ON s.id = sc.supplier_id
WHERE s.deleted_at IS NULL AND s.is_active AND s.email_verified_at IS NOT NULL
  AND s.upi_id IS NOT NULL AND s.upi_merchant_name IS NOT NULL;

GRANT SELECT ON public.retailer_supplier_directory, public.retailer_products, public.retailer_upi_payees, public.retailer_ledger, public.retailer_payment_terms TO retailer_svc;

-- Orders: the retailer service places orders and cancels Pending ones.
GRANT SELECT, INSERT ON supplier.orders, supplier.order_items TO retailer_svc;
GRANT UPDATE (status, updated_at) ON supplier.orders TO retailer_svc;
GRANT USAGE ON SEQUENCE supplier.orders_id_seq, supplier.order_items_id_seq TO retailer_svc;

-- Invoices: the retailer service reads them and accepts those in 'Invoice Sent'.
GRANT SELECT ON supplier.invoices, supplier.invoice_lines TO retailer_svc;
GRANT UPDATE (status, updated_at) ON supplier.invoices TO retailer_svc;

-- Connection codes: a supplier generates one for each retailer (supplier migration 0016). Connecting
-- finds the code, locks its row (SELECT ... FOR UPDATE needs an UPDATE right) and marks it used.
-- Reading every supplier's live codes gives this login nothing it lacks: it owns
-- retailer.supplier_connections and could add a connection without a code.
GRANT SELECT, UPDATE (used_at, used_by_retailer_id) ON supplier.supplier_connection_codes TO retailer_svc;

-- Cart holds and confirmed reservations (supplier revision 0045). On-hand stock remains supplier-only.
GRANT SELECT, INSERT, UPDATE, DELETE ON supplier.cart_holds TO retailer_svc;
GRANT SELECT (product_id, reserved_quantity, available_quantity), UPDATE (reserved_quantity, available_quantity, last_updated) ON supplier.inventory TO retailer_svc;

-- Notifications: placing an order and accepting an invoice tell the supplier (supplier migration 0037), in the same
-- transaction. The retailer service only adds rows; it can't read, change or delete them.
GRANT INSERT ON supplier.supplier_notifications TO retailer_svc;
GRANT USAGE ON SEQUENCE supplier.supplier_notifications_id_seq TO retailer_svc;
