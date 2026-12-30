# Retailer Service

_Last updated: 25 December 2026._

Backend for the Retailer portal in the GodaamPe app (`../src/Portals/Retailer`). It handles retailer registration (with email verification and privacy policy consent), sign-in, password reset and profiles (with an optional business logo), connecting to suppliers with one-time connection codes, carts, placing and cancelling orders, reading and accepting invoices, notifications (an invoice received, an order rejected, read and cleared; and telling suppliers of a new order or an accepted invoice), exporting a retailer's own data (Export My Data), and deleting the account and its data (Delete My Data). It implements the API contract in the [main README](../README.md#api-contract), including the catalogue and invoice routes, so both of the app's base URLs point here.

**Stack:** Python 3.12+, Flask 3, Flask-SQLAlchemy, Flask-Migrate (Alembic), Flask-JWT-Extended, PostgreSQL (psycopg2).

## What it owns and what it shares

The service shares one PostgreSQL database with the supplier portal (Python + Flask). The retailer side has its own schema and its own database login. The supplier service's tables are in the `supplier` schema, and the three views this service reads are in `public`.

| Data | Schema | This service can |
|---|---|---|
| retailers, refresh_tokens, email_codes, connection_code_failures, retailer_locations, supplier_connections, carts, cart_items, order_deliveries, invoice_acceptances | `retailer` | Everything (it owns them and runs their migrations) |
| suppliers | `supplier` | Read, through the view `public.retailer_supplier_directory` only |
| supplier_connection_codes | `supplier` | Read; set `used_at` and `used_by_retailer_id` (redeeming a code) |
| cart_holds | `supplier` | Read and manage temporary retailer holds |
| inventory | `supplier` | Lock by product ID and update reserved quantity, available quantity and last update only |
| products, categories, price_groups, retailer_price_groups, product_prices | `supplier` | Read, through the view `public.retailer_products` only |
| ledger_accounts, ledger_entries (and sent invoices) | `supplier` | Read, through the view `public.retailer_ledger` only: what the retailer owes each supplier |
| orders, order_items | `supplier` | Read; insert new orders; change `status` (Pending → Cancelled only) |
| invoices, invoice_lines | `supplier` | Read; change `status` (Invoice Sent → Accepted only) |
| supplier_notifications | `supplier` | Insert only: a supplier's notifications of a new order, a confirmed low-stock crossing and an accepted invoice (it can't read them; see [Notifications](#notifications)) |

The database enforces these limits through the grants in `sql/02_supplier_access.sql`, so a bug here cannot touch supplier data beyond them. Every query filters by the retailer ID from the JWT, never by an ID in the request body.

### Connecting, prices and stock

- **Connecting:** a retailer connects with a one-time 6-digit **connection code** the supplier generated on its Profile page (`supplier.supplier_connection_codes`, supplier migration 0016; 6 digits since supplier migration 0032). `POST /api/retailers/me/suppliers` takes `{ "connectionCode": "482913" }` (spaces and hyphens are ignored: `482 913`, `482-913`) and, in one transaction, locks the newest row with those digits (`SELECT ... ORDER BY id DESC LIMIT 1 FOR UPDATE`: the supplier service issues the same digits again 30 days after it last did), marks it used (`used_at`, `used_by_retailer_id`) and adds an Active row to `retailer.supplier_connections`. So a code connects one retailer, once: a second retailer sending the same code waits for the first, then gets 409 *Connection code already used*. A code works for 24 hours after it was generated and stops when the supplier generates a newer one (409 *Connection code expired*). A code for a supplier the retailer is already connected to gets 409 *Already connected* and stays unused. Text that isn't 6 digits (a supplier code, the supplier's ID as orders and invoices show it, or an `XXXX-XXXX-XXXX` code from before 0032) gets 400 *Invalid connection code*, "Connection codes are 6 digits. Enter the one your supplier gave you." An unknown code, or a deactivated or unverified supplier's code, gets 404 *Invalid connection code*. Apps released before connection codes send the field as `supplierCode`, which is still read; apps released before 6-digit codes can't type one.
- **Wrong codes** (`connections/service.py`): six digits can be guessed, so each 404 counts against the retailer in `retailer.connection_code_failures` (one row per retailer: `failures`, `window_started_at`; migration 0008). After `CONNECTION_CODE_MAX_FAILURES` (10) within `CONNECTION_CODE_FAILURE_WINDOW_MINUTES` (60) of the first, every code is refused, right ones too, with 429 `too_many_requests`, *Too many wrong codes*, "You've entered too many wrong connection codes. Try again in N minutes." until those minutes are up; the next wrong code after that starts a new count. The retailer's row is locked before the check, so parallel requests take turns and can't all slip under the limit. The 400s and 409s don't count, and connecting doesn't reset the count. Both settings are in `.env.example`.
- **Orders from before onboarding:** a supplier can invoice an offline retailer's orders from its ledger; when the retailer joins and the supplier links their account, those orders and invoices get the retailer's id and show here too. The supplier marks them `Fulfilled` and `Issued`: an `Issued` invoice reads as `Accepted` (nothing to accept, `acceptedAtUtc` null, so it can't be accepted), its order as `Fulfilled` with the invoiced total. A cancelled one (`Cancelled`) isn't shown, and its order reads `Cancelled`.
- **Cartage:** an invoice may charge delivery (`supplier.invoices.cartage`, supplier migration 0021, which must run before this service of the same release starts). The invoice detail and the order's `invoiceTotals` carry `cartage`; GST is on subtotal + cartage (see the next point), and `grandTotal` includes it. The supplier service reads `retailer.supplier_connections` (and `retailer.retailers`) itself.
- **GST:** since supplier migration 0042 (which must also run before this service of the same release starts), the supplier taxes each line at its product's GST rate (the cartage at the highest) and records how: `supplier.invoices.interstate` (true: IGST; false: CGST + SGST; null on an invoice from before), `cgst_amount`, `sgst_amount` and `igst_amount` (0 on an invoice from before; `tax_amount` is their total), and `supplier.invoice_lines.gst_rate` (a percentage; 0 when the invoice charges no GST; null on an invoice from before). The invoice detail and the order's `invoiceTotals` carry `interstate`, `cgstAmount`, `sgstAmount` and `igstAmount`, and each line its `gstRate`: null on an invoice from before, for an ordered product that wasn't supplied, and on an order's lines until its invoice is accepted. `taxRate` (a fraction) is the taxed lines' rate ÷ 100 when they share one, else tax ÷ (subtotal + cartage), and 0 when nothing is taxed; an invoice from before keeps tax ÷ (subtotal + cartage). The columns come with the invoice and line rows already read, so no request sends another statement (`invoices/lines.py`, `tests/test_invoice_gst.py`).
- **Prices:** each retailer pays the price in effect today (`effective_to` is a date and counts for that whole day) in its price group: the one the supplier assigned in `retailer_price_groups`, or the supplier's default (Standard) group if it has not assigned one. A product with no current price there is hidden, so a supplier with no price group shows an empty catalogue.
- **Stock holds.** Requires supplier migration 0045 and the updated grants in `sql/02_supplier_access.sql`. Orderable quantity is `inventory.available_quantity` less other retailers' active holds. Products without stock records are unavailable. The cart line fields `stockCheckedAtUtc` and `reservedUntilUtc` give the server snapshot and the hold deadline.
- **Timeout.** Configure `CART_HOLD_MINUTES` (1–1440, default 15). A quantity edit keeps an active line's deadline. After expiry the item stays saved, the units are free and reads never renew. A new add or explicit PUT can request a fresh hold. Checkout can also claim free stock directly. Removing, clearing and account deletion release holds.
- **Concurrency.** After locking the cart, writers lock inventory rows in product ID order, then read availability with a fresh PostgreSQL READ COMMITTED snapshot. Checkout revalidates every line, replaces holds with confirmed reservations and creates one order atomically. A conflict returns 409 without a partial order. Cancellation releases only reservations of orders actually changed from Pending to Cancelled. See `tests/test_reservations.py` for five-client races on PostgreSQL.
- **Blocked retailers:** the supplier portal sets `supplier_connections.status` to `Blocked`. Only `Active` connections can browse, add to a cart or order; anything else gets a 403.
- **Photos:** `imageUrl` is `SUPPLIER_MEDIA_BASE_URL` + `/media/products/<image_filename>`. Leave it unset and the client shows its placeholder.

### Balances

The **Make Payment** and **Make Invoice Payment** actions request `GET /api/balances/<supplierId>/upi`. The response contains `upiId`, `merchantName` and a base64 PNG in `qrPng`. The service returns 404 for a missing connection or unavailable payee. The QR leaves the amount open and uses INR. This read-only request never posts a payment or allocates an invoice.

Deploy the updated Supplier service shared views with `flask --app wsgi db upgrade` in Supplier-Service (revision 0050 or later) before starting the updated Retailer service. The new `public.retailer_upi_payees` view limits payee details to supplier connections. Install the updated Retailer requirements for local QR generation.

`GET /api/balances` and `GET /api/balances/<supplierId>` (`balances/`) show the retailer what it owes each supplier, as the supplier's ledger says: the Retailer Portal's **Balances** page. Read only: suppliers record payments in their portal.

- **Where it comes from:** the view `public.retailer_ledger`, which the supplier service keeps (`supplier_service/retailers/shared_views.py`, with the same statement in `sql/02_supplier_access.sql`). One row per line, so every query filters by the retailer's id: the entries the supplier recorded in an account linked to this retailer (`OpeningBalance`, `OfflineOrder`, `Payment`; voided ones aren't in the view, nor are offline accounts until the supplier links them), and the retailer's sent invoices as `OnlineOrder` (not drafts, and not offline invoices, which count through their entry). The supplier's notes and void reasons aren't in the view.
- **What is owed** = opening balances + orders − payments, the same figure as the supplier's Retailer Balances. Below zero means paid in advance.
- **The list** has every supplier the retailer is connected to (blocked ones too: a blocked retailer still owes), by name: `balance`, and `lastPaymentDate` / `lastPaymentAmount` (the latest day a payment was recorded and that day's total; null when none). Three statements, however many suppliers and lines.
- **A statement** is the whole history with one supplier, or the days `?from=2026-11-01&to=2026-11-30` (either may be left out; `common/requests.py: query_date`): `since`, `openingBalance`, `ordersTotal`, `paymentsTotal`, `balance`, then `orders` and `payments`, newest first (by day; an opening balance first in its day, then in the order recorded). The days are counted as the supplier's ledger of one retailer counts them: from a `from` day, `openingBalance` is what was owed before it (plus any opening balance entered in the dates) and `since` is the first listed line's day; up to a `to` day, `balance` is what was owed at the end of it and later lines are left out. 400 *Invalid date* for a day that isn't one (`from: enter a valid date.`), and *Invalid dates* for a `to` before `from` (`The To date can't be before the From date.`). A payment's `mode` is as the supplier shows it (Cash, UPI, Cheque, Bank transfer, Other). An order's `invoiceId` opens with `GET /api/invoices/<id>` (an offline order's invoice reads as Accepted). 404 *Supplier not found* for a supplier the retailer isn't connected to.
- **Days** are the suppliers' business days: an entry carries the day the supplier recorded it on, and an online order is on the day it was invoiced in `BUSINESS_UTC_OFFSET` (default `+05:30`; set it as the supplier service's).

### How orders map onto the supplier tables

- **Checkout:** one cart (one supplier) becomes one row in `supplier.orders` plus one `supplier.order_items` row per product, with status `Pending`.
  - The order row's own `product_id` and `price` hold the first line's values.
  - Its `ordered_qty` and `total_amount` hold the totals.
  - Order numbers come from the sequence `retailer.order_number_seq`, as `ORD-000001`.
- **Prices:** read live from the catalogue when the order is placed. Carts store only product IDs and quantities.
- **Changing a cart:** adding, changing a quantity, removing, emptying and checking out each lock the cart row (`FOR UPDATE`) before they touch its items (`carts/service.py`), so two changes to one cart take turns. Emptying one that a quantity change holds waits rather than deadlocking with it, and a remove that finds the cart emptied or checked out meanwhile answers with the empty cart, not a 500. `tests/test_carts.py` checks each one's SQL, compiled for PostgreSQL.
- **Supplier actions:** the supplier portal rejects orders and invoices them. The retailer app shows those changes as soon as they are saved. The invoice can differ from the order (see [Invoiced orders](#invoiced-orders)); `order_items` stay as the retailer ordered.
- **The order list** (`GET /api/orders`) shows each order's total as the sum of its `order_items` (quantity × unit price), or the invoice's grand total once accepted. Not `orders.total_amount`: the services write it as the same sum, but nothing enforces that. Each row's lines are summed by a correlated subquery, so a page sorted by date reads only its own orders' lines (`orders/service.py:_lines_total`); sorting by total sums every order the filters leave. The supplier service's migration 0036 adds the index `orders (retailer_id, order_date, id)`, which the list reads newest first; without it the list still works, only more slowly for a retailer with many orders.
- **Delivery address:** checkout sends `deliveryLocationId` (one of the retailer's `retailer_locations`), or nothing for the profile address. The address is copied, in the same transaction, into `retailer.order_deliveries`, keyed by the supplier's `orders.id`, so editing or deleting the location or the profile later doesn't change the order. `location_id` is cleared when the location is deleted. Orders placed before migration 0002 have no row and show the current profile address. The supplier's `orders.store_id` is left empty; the supplier portal should read `order_deliveries` for the ship-to address.
- **Default location:** at most one `retailer_locations` row per retailer has `is_default` (a partial unique index). When none has, the profile address is the default.

### Status mapping

Retailers see five statuses. The supplier's finer-grained lifecycle is folded into them, and once the supplier has invoiced, the invoice decides.

| Supplier order status | Invoice status | Retailer app shows |
|---|---|---|
| Pending | — | Placed (the only status the retailer can cancel) |
| Invoice Sent, Packing In Progress, In-Transit, Fulfilled | Invoice Sent | Awaiting Invoice Acceptance |
| Invoice Sent, Packing In Progress, In-Transit, Fulfilled | Accepted | Fulfilled |
| In-Transit, Fulfilled | none | Fulfilled |
| Supplier Reject | — | Supplier Rejected (with `rejection_reason`) |
| Cancelled | — | Cancelled |

Draft invoices are never shown to retailers. Accepting an invoice sets the invoice to Accepted; the retailer then sees the order as Fulfilled (the table above), whatever the supplier's order status. The supplier's order isn't changed: packing the invoice fulfils it in the supplier service, so it can be Invoice Sent or Packing In Progress when the retailer accepts. The service records who accepted it, and when, in `retailer.invoice_acceptances`.

### Invoiced orders

A sent invoice can differ from its order: the supplier may invoice less, nothing, more than was ordered, or products the retailer didn't order, and may change a line's `unit_price` for that invoice only (Price Groups and `order_items` keep theirs). A sent invoice never changes after it is sent. In `supplier.invoice_lines`, lines match order items by `product_id` (an order lists each product once), an added product has `ordered_quantity = 0`, and an order item invoiced at 0 has no line.

`invoices/lines.py` merges the two: every order item with its invoiced quantity (0 when there is no line), ordered price and invoiced price, then the added products (no ordered price). The invoice detail always shows that, so the retailer sees the differences before accepting. Once the invoice is Accepted, the order detail shows it too, with the invoice's totals as `invoiceTotals`, and the order list shows the invoice's grand total. Before that, orders show what was ordered.

The service only reads the invoice. It never rewrites `order_items` or `orders`: the supplier portal compares them with the invoice to show ordered against invoiced and to tell added products apart.

## Notifications

The Retailer Portal's **Notifications** page, and the Windows notifications the app shows while it is open. Nothing new is stored for them: `notifications/service.py` builds the list from the supplier tables this service already reads, so they can't disagree with the Orders and Invoices pages.

- **Request:** `GET /api/notifications` (access token required). 200 with `Cache-Control: no-store` (the app asks every 30 seconds):

  ```json
  {
    "items": [
      {
        "id": "invoice-45",
        "kind": "invoice_received",
        "title": "New invoice INV-0001-202612-0045",
        "message": "Lavanya Traders sent an invoice for ORD-000123, ₹11,800.00. Check it and accept it on Invoices.",
        "createdAt": "2026-12-07T10:15:00Z",
        "orderId": null,
        "invoiceId": 45,
        "productId": null
      }
    ],
    "unreadCount": 3
  }
  ```

  | `kind` | Each one is | `createdAt` | `title` | `message` |
  |---|---|---|---|---|
  | `invoice_received` | an invoice a supplier sent the retailer: the invoices the Invoices list shows (this retailer's, not a draft or a cancelled one), less those of orders placed before onboarding (`ledger_account_id` set: they arrive settled) | `invoices.invoice_date`, set when the supplier sends it | `New invoice INV-…` | `Lavanya Traders sent an invoice for ORD-000123, ₹11,800.00. Check it and accept it on Invoices.` (the grand total) |
  | `payment_due` | A connected supplier enabled reminders and a positive balance remains after 30, 60, 90 or 180 days from the last payment or first unpaid charge. Supplier migration 0049 provides `public.retailer_payment_terms`. | Start of the due business day or the later activation, connection or recording time | `Payment due to Lavanya Traders` | The outstanding amount and due date. Opens Balances. |
  | `order_rejected` | an order of the retailer's that a supplier rejected (`Supplier Reject`) | `orders.rejected_at` (supplier migration 0037), else `updated_at` | `Order ORD-000123 rejected` | `Lavanya Traders rejected your order: Out of stock.` with the supplier's reason (no full stop added when it ends in `.`, `!` or `?`), or `Lavanya Traders rejected your order.` without one |

  - `items` are the newest 50 newer than the cleared marker (all of them while it is NULL), newest first; `unreadCount` counts every one newer than the read marker, not only the 50. Once anything has been cleared the read marker is never before the cleared marker, so the count never includes a cleared one.
  - `id` never changes: `invoice-<invoice id>` or `order-<order id>`. `invoiceId` or `orderId` is what it is about, the id `GET /api/invoices/<id>` and `GET /api/orders/<id>` take (the other null); `productId` is always null here.
  - The supplier is named from `public.retailer_supplier_directory`, as everywhere else (*Your supplier* if it isn't there). Money is written with the rupee sign, Indian grouping and two decimals (`₹1,12,000.00`; `common/money.py`).
  - Two statements after the session check, however many there are (a `UNION ALL` of the invoices and the orders, then its count): `tests/test_query_counts.py` keeps it so. The list reads each kind newest first and only its newest 50 (a `LIMIT` inside each arm of the `UNION ALL`), so a retailer with years of invoices isn't sorting all of them every 30 seconds; the invoices are read through the supplier service's index on `invoices (retailer_id, invoice_date)`. The count still covers every one newer than the read marker. The cleared marker filters each arm before its `LIMIT`, so cleared ones don't take the place of ones still listed, and the statements stay two. The rejected orders are read through the supplier service's partial index on `orders (retailer_id, rejected_at) WHERE status = 'Supplier Reject'` (its migration 0037). The status is written into the SQL, not bound as a parameter, so the plan can use that index whichever driver sends the query (`notifications/service.py`, `_REJECTED`).
- **Marking read:** `POST /api/notifications/read` with `{"upTo": "<a createdAt from the list>"}`. 204. The account's read marker (`retailer.retailers.notifications_read_at`, `timestamptz`, migration 0009) becomes `upTo` when that is later than it is, so a stale request from another window never takes it back, and never later than now. A time without an offset is UTC. `upTo` missing, blank, not a string, not a time, or a time with no UTC equivalent (before year 1 or after year 9999 once converted): 400 "Notifications not updated" with "Send the time of the newest notification read." A NULL marker means since the account was created, so a new account starts with nothing unread; 0009 set it to the migration's time for the accounts there were.
- **Clearing (Clear All):** `POST /api/notifications/clear` with `{"upTo": "<the createdAt of the newest notification listed>"}`. 204. The account's cleared marker (`retailer.retailers.notifications_cleared_at`, `timestamptz`, migration 0010) becomes `upTo` when that is later than it is, never later than now, and the list then holds only what is newer. What is cleared is read, so the read marker moves forward to the same time in the same UPDATE (`notifications/service.py`, `clear`: one statement, which checks both markers itself, so a stale request takes neither back). `upTo` is read as for marking read; when it is missing or isn't a time: 400 "Notifications not cleared" with "Send the time of the newest notification cleared." NULL means nothing has been cleared, which is where every account starts (0010 sets nothing). Clearing is the account's own: the invoices and orders aren't touched, and the supplier sees no change.
- **What this service tells suppliers,** in the same transaction as what it tells of, by inserting a row in `supplier.supplier_notifications` (the supplier service shows it to its users whose role has the row's permission):

  | When | `kind` | Seen by | `title` | `message` |
  |---|---|---|---|---|
  | Checkout places an order (`orders/service.py:place_order`) | `order_placed` | `orders.view` | `New order ORD-000123` | `Shree Ganesh Kirana Stores ordered 3 products, ₹12,000.00.` (`1 product` for one; the order's total) |
  | The retailer accepts an invoice (`invoices/service.py:accept_invoice`) | `invoice_accepted` | `invoices.view` | `Invoice INV-… accepted` | `Shree Ganesh Kirana Stores accepted the invoice for ORD-000123, ₹11,800.00.` (the grand total) |

  The business name is the retailer's. A checkout or an acceptance that fails writes nothing. This service may only insert there (`GRANT INSERT` on the table and `USAGE` on `supplier_notifications_id_seq`, in `sql/02_supplier_access.sql` and the supplier service's `shared_views.py`), so the insert asks for no id back (`supplier_tables.py`: `implicit_returning=False`).
- **Release order:** the supplier service's migration 0037 (the table, `orders.rejected_at`) and its grants must be in place before this release starts, and this service's migration 0009 before it serves requests: checkout, accepting an invoice and the Notifications page need them. Migration 0010 (the cleared marker) must also run before the release that brings Clear All starts: the service reads the column whenever it loads a retailer, so until then every signed-in request fails.

## Email verification and password reset

A new registration stays pending until the retailer proves they own its email address by typing a 6-digit code that the service emails them. Sign-in is refused until then. A forgotten password is reset the same way, with a code. The code is in `auth/routes.py`, `auth/email_codes.py` (the codes) and `common/mail.py` (sending).

| Call | Body | Answer |
|---|---|---|
| `POST /api/auth/register` | the registration, with `privacyPolicyVersion` and the optional `marketingOptIn` (see [Privacy policy consent](#privacy-policy-consent)) | 201 `{ email, verificationEmailSent }`, and a verification code is emailed. No retailer code or id: the retailer code comes back from `verify-email`. |
| `POST /api/auth/login` | `{ email, password }` | For a pending account with the right password: 403 `email_not_verified` and no session. A new code is emailed unless one went out within the cooldown. |
| `POST /api/auth/verify-email` | `{ email, code }` | 200 `{ email, retailerCode }`. It doesn't sign in: the app signs in next. |
| `POST /api/auth/verify-email/resend` | `{ email }` | 204. An unknown or already verified email gets the same 204 and nothing is sent. 429 within the cooldown, 503 when the email couldn't be sent. |
| `POST /api/auth/password-reset/request` | `{ email }` | 204. An unknown email gets the same 204 and nothing is sent. 429 or 503 as for resend. Pending accounts can reset too. |
| `POST /api/auth/password-reset/confirm` | `{ email, code, newPassword }` | 204: the password is changed, every session of the retailer ends, and a pending account becomes verified (the code proved the email). It doesn't sign in. |

- **Registering again:** an email that is verified gets the usual 409. A pending one is replaced in place: the new registration's email spelling, profile, password, logo (or no logo) and privacy policy consent overwrite the old ones, the id and retailer code stay, and a new code goes out. So someone who mistyped or abandoned a registration can start again.
- **Codes:** 6 random digits. Only an HMAC-SHA256 of `purpose:retailer id:code`, keyed with `JWT_SECRET_KEY`, is stored, in `retailer.email_codes`: one row per retailer and purpose (`verify` or `reset`), replaced whenever a code is sent. A code works for `EMAIL_CODE_TTL_MINUTES` (15), and stops working after `EMAIL_CODE_MAX_ATTEMPTS` (5) wrong guesses even if the next guess is right. Using it deletes it. Spaces in a typed code are ignored, and anything that isn't 6 digits is wrong without counting as a guess. Another code for the same purpose may be sent `EMAIL_CODE_RESEND_SECONDS` (60) after the last; registering is exempt. When an email can't be sent, its code is deleted again, so a failed send leaves nothing to guess and starts no cooldown.
- **Errors** are RFC 7807 problems with an extra `code` member, which the app acts on:

  | `code` | Status | `title` | `detail` |
  |---|---|---|---|
  | `email_not_verified` | 403 | Sign-in failed | "Verify your email address to finish registering." followed by "We've sent a code to {email}.", or "Enter the code we sent to {email}." (a code went out within the cooldown, so nothing new was sent), or "Use Resend Code to get a code." (sending failed) |
  | `invalid_code` | 400 | Verification failed (verify) / Password not reset (reset) | "The code is wrong or has expired. Check the latest email we sent, or send a new code." Also the answer for an unknown email. |
  | `already_verified` | 409 | Verification failed | "This email address is already verified. Sign in to continue." |
  | `too_many_requests` | 429 | Code not sent | "We sent a code less than a minute ago. Check your email, or try again in a minute." |
  | `email_not_sent` | 503 | Code not sent | "We couldn't send the email just now. Please try again in a few minutes." |

  `{email}` is the email as stored. Other errors have no `code`: a blank or malformed email on resend or reset request is a 400 "Code not sent" with "Email is required." or "Enter a valid email address." (an address at the reserved `.invalid` domain counts as malformed, when registering too: see [Delete My Data](#delete-my-data)), and a `newPassword` that breaks the password rule is a 400 "Password not reset" with the rule, checked before the code. Sales Hub's store linking (sales-service) signs in here, and tells `email_not_verified` apart from wrong credentials by this `code`.
- **Sending:** over SMTP when `MAIL_SMTP_HOST` is set (with `MAIL_SMTP_PORT`, `MAIL_SMTP_USERNAME` and `MAIL_SMTP_PASSWORD`, `MAIL_SMTP_SECURITY` = `starttls`, `ssl` or `none`, `MAIL_FROM` and `MAIL_TIMEOUT_SECONDS`; see `.env.example`). Without it, each email's plain text, code included, is written to the service's log as a warning that starts "Email not sent: MAIL_SMTP_HOST is not set.": that is how you read codes in local development. An email sent over SMTP is plain text with an HTML version: the GodaamPe logo with its tagline above the same words, the code in bold, signed GodaamPe. The logo is `retailer_service/common/godaampe-logo.png`, embedded in the email (email clients don't show SVG); `pwsh eng\Generate-EmailLogo.ps1` makes it from the app's `GodaamPeLogo.svg`. `MAIL_BACKEND` (`smtp` or `log`) overrides the choice. A failed SMTP send is logged without the email's text. Registration still succeeds then, with `verificationEmailSent: false`, and the app offers Resend code.
- **Existing accounts:** migration 0005 (`0005_email_verification.py`) adds `retailer.retailers.email_verified_at` (NULL while pending) and the `retailer.email_codes` table, and marks every retailer that already exists as verified at its `created_at`, so they keep signing in. Only verified retailers can sign in, so only they can connect to suppliers or appear to them.
- **Limits:** an unknown email gets the same answer as an account with nothing to send, but a 429 or a 503 shows that an email has an account. Codes are limited per account (cooldown and guess limit), not per client address.

## Sessions and refresh tokens

Signing in (once the email is verified) returns an access token (`token`, a JWT that lasts `JWT_EXPIRES_HOURS`) and a refresh token (`refreshToken`, a random string that lasts `REFRESH_TOKEN_EXPIRES_DAYS`). The code is in `auth/sessions.py`.

- **Renewing:** `POST /api/auth/refresh` with `{ refreshToken }` returns a new pair. It needs no access token. Each refresh token works once: the response carries its replacement, which starts a new `REFRESH_TOKEN_EXPIRES_DAYS`. So a session ends after that many days without use.
- **Reuse:** presenting a refresh token that was already exchanged means a copy exists. The service then ends the whole session: its newer refresh token and its access tokens stop working, and whoever holds them signs in again. So a client must not send two refreshes with the same token at once. It should send one and have every other request wait for its result.
- **Signing out:** `POST /api/auth/logout` with `{ refreshToken }` ends that session and always returns 204.
- **Password change:** ends every other session of the retailer. The device that made the change stays signed in.
- **Password reset** (`POST /api/auth/password-reset/confirm`, see above): ends every session of the retailer, on every device.
- **Delete My Data** (see [below](#delete-my-data)): deletes every refresh token of the retailer, and from the next request every access token of the deleted account is refused, because the account's `deleted_at` is set.
- **Immediate effect:** access tokens carry the session id as `sid`, and each request checks that its session hasn't been ended. Signing out, a password change or reset, or reuse therefore takes effect at once, not when the access token expires. Tokens issued before migration 0003 have no `sid` and stay valid until they expire.
- **Storage:** `retailer.refresh_tokens` holds one row per token, with the token's SHA-256 digest and never the token itself. A retailer's expired rows are deleted each time that retailer signs in or refreshes.
- **Renewing as the session ends:** a refresh token is refused when any token of its session has been revoked, not only when it has been itself. Signing out, a password change or a reuse revokes the session's tokens there are at that moment, so a renewal running at the same moment can add one that was missed; that token can't renew the ended session.
- **Errors:** an unknown, expired, used or ended refresh token gets a 401 with "Your session has expired. Please sign in again.", the same response as an expired access token.

## Business name

The business name is set when registering and can't be changed afterwards. `PUT /api/retailers/me` doesn't need `businessName`: left out, null, blank or the same name (trimmed) keeps it, and any other is a 400 "Profile not saved" / "The business name can't be changed after registering." (`check_business_name_kept` in `auth/validation.py`). Until the email is verified, registering again with the same email still replaces a pending registration, name included. The app's Profile page shows it read-only and doesn't send it.

## Business logo

A retailer can upload a logo when registering, and upload, change or remove it later from the app's Profile page. The app shows it in its menu, and next to the GodaamPe logo on its sign-in page right after the business registers and when it signs out. The code is in `auth/routes.py` and `auth/validation.py`.

- **Uploading:** `POST /api/auth/register` takes an optional `"logo": {"contentType": "image/png" | "image/jpeg", "data": "<base64>"}`. Leaving it out, or `null`, registers without a logo. The image must be 1 byte to `LOGO_MAX_BYTES` (512 KB, set in `config.py`, the same limit as the app's `BusinessLogo.MaxBytes`) once decoded, and its first bytes must match `contentType` (PNG `89 50 4E 47 0D 0A 1A 0A`, JPEG `FF D8 FF`). Anything else is a 400 "Registration failed" with "The logo must be a PNG or JPEG image.", "The logo must be 512 KB or smaller." or "The logo could not be read: its data is not valid base64.", and nothing is saved. Registering again before the email is verified replaces the logo, or removes it when the new registration has none.
- **Reading:** `GET /api/retailers/me/logo` (access token required) returns the image itself with its stored `Content-Type` and `Cache-Control: no-store`, or a 404 "Logo not found" when the retailer has none. The app calls it after each sign-in to refresh its copy, and on Profile.
- **Changing:** `PUT /api/retailers/me/logo` (access token required) takes `{"logo": {"contentType", "data"}}`, checked exactly as registration checks it (same limit and messages), and replaces the retailer's logo, or adds one when they have none: 204. A missing or `null` logo is a 400 "Logo not saved" with "The logo must be a PNG or JPEG image."; any other invalid logo is a 400 "Logo not saved" with registration's message, and the old logo stays.
- **Removing:** `DELETE /api/retailers/me/logo` (access token required) clears it: 204, also when there was none.
- **Storage:** `retailer.retailers.logo` (`bytea`) and `logo_content_type`, both nullable, added by migration 0004 (`0004_retailer_logo.py`). The logo column is deferred, so the retailer row loaded on every request doesn't carry the image, and the logo is never part of the profile or sign-in JSON, nor of [Export My Data](#export-my-data), which says only whether there is one.

## Privacy policy consent

The app's registration page shows the GodaamPe Privacy Policy and registers only once the person accepts it. They may also tick "Send me promotional offers and new product launches", which starts unticked. The service keeps both with the account and refuses a registration that didn't accept the policy. The code is in `auth/routes.py` and `auth/validation.py` (`read_consent`).

- **Request:** `POST /api/auth/register` takes `"privacyPolicyVersion"`, the version of the policy the person accepted (the app sends `"2026-12-07"`), and an optional `"marketingOptIn"`, `true` or `false` (`false` when left out). The answer doesn't change.
- **Refused:** a `privacyPolicyVersion` that is missing, not a string, blank, or longer than 32 characters once trimmed is a 400 "Registration failed" with "Accept the privacy policy to register.". A `marketingOptIn` that is sent but isn't JSON `true` or `false` (`0`, `1`, `"true"` and `null` aren't) is a 400 "Registration failed" with "marketingOptIn must be true or false.". Both are checked after the other fields and before anything is saved or emailed.
- **Storage:** `retailer.retailers.privacy_policy_version` (`varchar(32)`, trimmed), `privacy_policy_accepted_at` (`timestamptz`: the service's UTC time when the registration was saved) and `marketing_opt_in` (`boolean`, not null, default `false`), added by migration 0006 (`0006_privacy_policy_consent.py`). Retailers registered before it keep no version or time, and `false`. Registering again before the email is verified replaces all three; a verified email's 409 leaves them as they were. [Delete My Data](#delete-my-data) erases them (no version or time, and `false`). The service reads these columns whenever it loads a retailer, so 0006 must run before this release starts.
- **Not shared:** only [Export My Data](#export-my-data) carries them, to the retailer they belong to; no other response does (the profile and sign-in included), and `PUT /api/retailers/me` ignores them. This service grants no other login access to `retailers`; sales-service's `03_retailer_access.sql` grants only its `id`, `address` and `city`.

## Export My Data

The GodaamPe Privacy Policy promises that signed-in users can export their data as an Excel (.xlsx) file, choosing which data. The app's Profile page has an **Export My Data** button for it. The app asks this service for the data as plain tables and writes the workbook itself, with one writer that all three portals share, so supplier-service and sales-service answer the same request in the same shape. The code is in `export/service.py`.

- **Request:** `GET /api/retailers/me/export?sections=account,orders` (access token required). `sections` lists section ids from the table below, separated by commas; spaces around an id and empty items are ignored, and an id given twice counts once. Leaving it out, or sending it empty, exports every section. An id that isn't one of them (they are matched exactly, so `Orders` isn't one) is a 400 "Export failed" with "Unknown export section: {id}.", for the first such id.
- **Answer:** 200 `{"sheets": [{"name": "Orders", "columns": ["Order number", ...], "rows": [["ORD-000001", ...], ...]}, ...]}` with `Cache-Control: no-store`. The sheets come in the table's order, whatever order the sections were asked in, and a section with nothing in it still gives its sheets, with no rows. Each row has one cell per column: a string, a number or `null` (empty).
  - Money and quantities are numbers. Yes/no values are `"Yes"` or `"No"`. Empty text is `null`.
  - Timestamps are `"YYYY-MM-DD HH:MM:SS"` in UTC, cut to the second, in a column (or Account field) whose name ends in " (UTC)". Order and invoice dates are timestamps too, so they keep their time.
  - Statuses and location types read as the app shows them ("Awaiting Invoice Acceptance", "Supplier Rejected", "Awaiting Acceptance", "Profile").
- **Only the retailer's own data,** filtered by the id in its token like every other query here. It never holds a password hash, a token or session, an email code or the logo's bytes.
- **Statements:** a fixed number, however much data there is: 1 for the session check and the retailer, then account 0, locations 1, suppliers 1, orders 2, invoices 3 and carts 1 (9 for everything). `tests/test_query_counts.py` keeps it so.

| Section | Sheet | Rows, in order | Columns |
|---|---|---|---|
| `account` | Account | One per field | Field, Value. The fields: Retailer code, Business name, Contact person, Email, Phone, Address, City, State, Country, Postal code, GST number, Logo (Yes/No), Registered (UTC), Email verified (UTC), Privacy policy version, Privacy policy accepted (UTC), Promotional offers (Yes/No) |
| `locations` | Delivery locations | The profile address (named after the business), then the warehouses and stores by name, as on the app's Locations page | Name, Type, Phone, Address, City, State, Country, Postal code, Default (Yes/No) |
| `suppliers` | Suppliers | Every connection, Active or Blocked, oldest first | Supplier, Supplier code, Status, Connected (UTC), Contact email, Contact phone, City |
| `orders` | Orders | One per order, oldest first (order date, then id) | Order number, Order date (UTC), Supplier, Supplier code, Status, Status updated (UTC), Rejection reason, Delivery location, Delivery location type, Delivery phone, Delivery address, Delivery city, Delivery state, Delivery country, Delivery postal code, Ordered units, Ordered total, Invoice number, Invoice total |
| | Order lines | One per ordered product: the orders in the same order, each order's products as ordered | Order number, Product code, Product name, Quantity, Unit price, Line total |
| `invoices` | Invoices | One per invoice the retailer can see (not drafts or cancelled ones), oldest first (invoice date, then id) | Invoice number, Invoice date (UTC), Order number, Supplier, Supplier code, Status, Accepted (UTC), Subtotal, Cartage, GST rate (%), Tax, Supply, CGST, SGST, IGST, Grand total |
| | Invoice lines | The invoices in the same order, each invoice's lines as its detail lists them | Invoice number, Product code, Product name, Ordered quantity, Ordered price, Invoiced quantity, Unit price, Line total, GST rate (%) |
| `carts` | Carts | One per product in a cart: carts in the order they were started, products in the order they were added | Supplier, Supplier code, Product code, Product name, Quantity, Unit price, Line total |

- **Account:** Logo is "Yes" when the retailer has one; the image isn't read. Retailers registered before migration 0006 have no privacy policy version or acceptance time.
- **Delivery locations:** exactly one row is the default, the profile address when no location is (as at checkout).
- **Orders:** the delivery columns are the order's own copy of the address (`order_deliveries`); an order from before migration 0002 has none and shows the profile address, as the order detail does. Ordered units and Ordered total are what was ordered, at the ordered prices, and Order lines are always what was ordered. Invoice number and Invoice total are the order's invoice once the supplier has sent it (empty before); the Invoices sheets say what was invoiced.
- **Invoices:** Accepted (UTC) is when the retailer accepted it here (`invoice_acceptances`): empty while it waits, and for the invoice of an order placed before onboarding, which arrives settled. GST rate (%) is the invoice detail's `taxRate` as a percentage (18 for 18% GST). Supply says how the GST was charged, as supplier-service's export does: "Within the state (CGST + SGST)" or "Interstate (IGST)"; it is blank on an invoice from before supplier migration 0042, whose CGST, SGST and IGST are 0. An invoice line's GST rate (%) is its `gstRate`: blank on such an invoice and for a product that wasn't supplied. Invoice lines come from `invoices/lines.py`, like the invoice detail: every ordered product with the quantity invoiced (0 when it wasn't supplied), then the products the supplier added (Ordered quantity 0, no Ordered price).
- **Carts:** at today's price for this retailer, since carts don't store prices (empty when the supplier has no current price for the product). A product the retailer's catalogue no longer has is left out, as in the app.

## Delete My Data

The GodaamPe Privacy Policy (§6.2) promises that a signed-in user can delete their account and the data that goes with it from the app's account settings, confirming who they are with their password, and that deletion is permanent. The app's Profile page has a **Delete My Data** button for it. A retailer account is one business with no staff, so deleting it closes that business's account. It happens at once, in one transaction, with no grace period and no undo. The code is in `deletion/service.py`.

- **Request:** `POST /api/retailers/me/delete` (access token required) with `{"password": "..."}`. 204, no body.
- **Refused:** a 400 "Data not deleted", and nothing changes:

  | Request | `detail` |
  |---|---|
  | `password` missing, `null`, not a string, empty or only spaces (also when the body isn't a JSON object) | Enter your password to delete your data. |
  | The wrong password. It is checked as typed, without trimming, as sign-in checks it. | The password is incorrect. |

- **Closed for good:** `retailers.deleted_at` is set. From then on:
  - Signing in with the old email and password gets exactly the 401 an unknown email gets. Resend code and password reset answer as for an unknown email and send nothing.
  - Every access token of the account is refused at once. The request after the delete gets 401 "Your session has expired. Please sign in again."; a token from before migration 0003, which has no `sid`, gets 401 "Your account could not be found.". The refresh tokens are deleted, so refreshing gets the same 401.
  - Every route that needs a signed-in retailer answers 401, Export My Data and Delete My Data included.
  - The email can register a new account. It starts empty: a new id and retailer code, and nothing of the deleted account.

| Data | What happens | Why |
|---|---|---|
| Contact person, phone | Erased: empty text | Personal data. The columns are NOT NULL, and the supplier service reads them. |
| Email | Replaced by `deleted-<id>@deleted.invalid` | Personal data. The placeholder is unique, so the address is free to register again. `.invalid` is reserved (RFC 2606), so it is never a real address. Registration, resend and password reset refuse `.invalid` addresses ("Enter a valid email address."), so no one can take the placeholder before a deletion needs it. |
| Password hash | Replaced by `!`, which matches no password | Nobody can sign in. |
| Logo and its content type | Erased: NULL | Personal data. |
| When the email was verified; privacy policy version and acceptance time; promotional offers | Erased: NULL, NULL, NULL, `false` | Personal data, about the erased email and consent. |
| When the account last read and last cleared its notifications (`notifications_read_at`, `notifications_cleared_at`) | Erased: NULL, in the same UPDATE | No one needs them. The notifications themselves aren't stored ([Notifications](#notifications)), so there are none to delete. |
| Sessions (`refresh_tokens`), emailed codes (`email_codes`) and the count of wrong connection codes (`connection_code_failures`) | Deleted | The account can't be used again. |
| Carts and their items | Deleted | No one else needs them. |
| Delivery locations (`retailer_locations`) | Deleted | No one else needs them: every order keeps its own copy of its delivery address. |
| Supplier connections (`supplier_connections`) | Deleted | See below. |
| Orders, order lines, invoices and invoice lines (supplier tables) | Kept as they are, except that Placed orders are cancelled (below) | Tax and accounting records, and the supplier's records too. |
| Each order's delivery address (`order_deliveries`) | Kept: type, name and address. The phone number is erased and `location_id` cleared. | The ship-to on the order and its invoice. The phone isn't part of that record, and the location is gone. |
| Invoice acceptances (`invoice_acceptances`) | Kept | Who accepted the supplier's invoice and when: part of the supplier's record. |
| The retailers row's id, retailer code, business name, GST number, address, city, state, country and postal code | Kept, with `created_at`, `updated_at` and `deleted_at` | The buyer on the kept orders and invoices. The supplier service bills them to it, and sales-service reads its address. |
| The supplier's own rows about the retailer: its price group, settings, ledger account and entries, and the connection code the retailer used | Left alone (this service can't change them) | The supplier's records. |

- **Placed orders** (supplier status Pending, not invoiced yet) are cancelled the way `POST /api/orders/<id>/cancel` cancels one: status `Cancelled` and a new `updated_at`, in one UPDATE that checks the status. The supplier sees them as cancelled by the retailer, so it ships nothing to a closed account. Orders the supplier has already invoiced, rejected or shipped stay as they are.
- **Supplier connections are deleted, not blocked.** The supplier's kept records don't depend on them. The supplier service shows orders, bills invoices and keeps the ledger from the retailers row, by id. Its online ledger account exists for every retailer it has invoiced, whether or not they are connected. Deleting the connections takes the closed account off the supplier's Retailers list, its dashboard, and its price-group and circle counts. It also stops the supplier from activating the account, changing its price group, GST or area, or linking an offline ledger account to it, which would move offline orders and invoices onto an account no one can open. A supplier that closes its own business sets its connections to Blocked instead, because the supplier service may only change their status.
- **What the other services see:** the supplier service shows the kept retailers row on the orders and invoices: the business name, retailer code, GST number and address, an empty contact person and phone, and the placeholder email. Sales Hub reads the address and city. A Sales Hub store linked to the account keeps the link, which is sales-service's own data. A store that receives at the profile address still sees the accepted invoices delivered there. A store that received at one of the deleted store locations can't receive from them any more.
- **Statements:** 17 with carts and pending orders, including clearing holds and releasing confirmed reservations in bulk. The first loads the retailer with the session check. Then come locks on the retailer row and on its carts, and one DELETE or UPDATE each for cart items, carts, orders, connections, deliveries, locations, sessions, codes, the count of wrong connection codes and the retailers row. The carts are locked and deleted before the orders are cancelled. So a checkout running at the same moment either finishes first, and its order is cancelled, or finds its cart gone. `tests/test_delete_my_data.py` keeps the count.
- **Storage:** `retailer.retailers.deleted_at` (`timestamptz`, NULL for a live account), added by migration 0007 (`0007_retailer_deleted_at.py`). Retailers that exist when it runs stay live. The service reads this column whenever it loads a retailer, so 0007 must run before this release starts.

## Supplier schema assumptions

`supplier_tables.py` lists exactly the columns this service uses, and the views in `sql/02_supplier_access.sql` are the only way it reads suppliers, products and the ledger. If the supplier service changes these tables, update both and re-run the script (it is safe to re-run, but a view whose columns change needs `DROP VIEW` first).

- **Order numbers** must be unique per supplier. This service numbers its orders `ORD-000001`, and the supplier's seed data uses `ORD-YYYYMM-NNNN`, so they cannot collide today.
- **Retailer ids:** the supplier's `retailer_id` columns hold `retailer.retailers.id`. The supplier service's own `seed.py` invents retailer ids, which would clash with real retailers; don't seed a database that has real retailers.
- **Schema name:** the tables are in `supplier` (the default `SUPPLIER_SCHEMA`). If the supplier side ever moves them, change that setting and the `supplier.` references in `02_supplier_access.sql`. The views stay in `public`.

## Set up a database (Docker Postgres or RDS)

Run these in order. Steps 1 and 3 are once per environment; step 2 runs on every deploy.

1. **As the database admin** (`postgres` in Docker, the master user on RDS), create the service's login and schema:
   ```sh
   psql "$ADMIN_DATABASE_URL" -f sql/01_retailer_schema.sql
   psql "$ADMIN_DATABASE_URL" -c "ALTER ROLE retailer_svc PASSWORD '...'"
   ```
   Keep the password out of version control: in `.env` locally, and in AWS Secrets Manager on AWS.
2. **Configure:** copy `.env.example` to `.env`, then fill in `DATABASE_URL` (as `retailer_svc`), a new `JWT_SECRET_KEY`, and `SUPPLIER_MEDIA_BASE_URL` (where the supplier service is reachable, for product photos). Outside local development also fill in the `MAIL_*` settings for your SMTP server and `MAIL_FROM`: without `MAIL_SMTP_HOST`, verification and password reset codes only reach the service's log (see [Email verification and password reset](#email-verification-and-password-reset)).
3. **Migrate:**
   ```sh
   python -m venv .venv
   .venv\Scripts\activate          # Windows; on Linux/macOS: source .venv/bin/activate
   pip install -r requirements-dev.txt
   flask --app wsgi db upgrade
   ```
   Alembic keeps its version table in `retailer.alembic_version`, so it never collides with the supplier service's migrations.
4. **Create the views and grants**, after the migration above (the products view reads `retailer.supplier_connections`). They must be created by the owner of the supplier tables, not by `retailer_svc`: a view runs with its owner's rights, and `retailer_svc` can't read those tables directly. Either:
   - run the supplier service's `flask db upgrade`. At the end of every upgrade it creates or updates the views and these grants (`supplier_service/retailers/shared_views.py`). If it ran before this service's migration, it created only `retailer_supplier_directory` and warned; run it once more. Or:
   - run this script as the owner of the supplier tables:
     ```sh
     psql "$SUPPLIER_DATABASE_URL" -f sql/02_supplier_access.sql
     ```
   The two hold the same statements; keep them identical (a supplier-service test compares them). Either is safe to re-run. The supplier service's `flask db upgrade` refreshes the views after its own migrations; after other changes to these tables, re-run one of them. The supplier migrations 0002 and 0007 only replace `retailer_products` when it already exists: on a new database, nothing creates the views until step 4.
5. **Let the supplier service in.** It reads and writes the `retailer` schema: it needs `USAGE` on the schema, `SELECT` on `retailers`, `supplier_connections`, `order_deliveries` and `invoice_acceptances`, and `UPDATE (status, updated_at)` on `supplier_connections`. This repo doesn't script that, because the supplier's database login isn't known here. In the Docker setup both services use `postgres`, so it works without it.
6. **Let sales-service in**, if Sales Hub is deployed. It reads a few columns of `retailers`, `retailer_locations` and `order_deliveries` (a store's delivery location, and which invoices were delivered there). Run its script as the owner of these tables (`retailer_svc`), after this service's migrations: `psql "$RETAILER_DATABASE_URL" -f ../sales-service/sql/03_retailer_access.sql`. A migration that renames or drops one of those columns breaks Sales Hub's Receive Stock: change `sales-service/sales_service/retailer_tables.py` and that script with it.

## Run it

```sh
python run.py                                                # development, http://127.0.0.1:7101
docker build -t retailer-service:local .
docker run --rm --env-file .env retailer-service:local flask --app wsgi db upgrade
docker run --rm --env-file .env -p 7101:8000 retailer-service:local
```

The multi-stage image contains only runtime dependencies and application code, runs as UID 10001, and checks `/health`. Run migrations as a one-off release step before starting the new image; the server does not migrate on startup. Ensure `DATABASE_URL` names a database reachable from inside the container (`localhost` means the container itself). Supply production secrets at runtime, never in the image.

Gunicorn runs with 3 processes of 4 threads each (`--worker-class gthread --threads 4`): a request waiting on the mail server (up to `MAIL_TIMEOUT_SECONDS`, 10 s) holds one thread, not a whole process. The service keeps no state of its own between requests (sessions, codes and carts are in the database), and each process's database pool (SQLAlchemy's default 5, plus up to 10 overflow) covers its 4 threads. Count 3 × 15 connections per pod at most when sizing PostgreSQL's `max_connections`.

`GET /health` returns `{"status": "ok"}`. The app already points the Retailer portal at it: in `src/App/appsettings.json`, `Retailer:Api` has both base URLs at `http://127.0.0.1:7101/` and `UseMockBackend` set to `false` (set it to `true` for the built-in demo data instead).

## GitHub Actions deployment

`.github/workflows/ci-cd.yml` runs the full test suite and builds, health-checks and scans the Docker image on pushes and
pull requests. A push to the repository's default branch publishes
`<DOCKER_USERNAME>/<DOCKER_REPOSITORY>:retailer-service-<commit-sha>` to Docker Hub. GitOps manifest updates are
disabled, so the workflow does not deploy the image to the infrastructure repository.

Configure repository secrets `DOCKER_USERNAME` and `DOCKERHUB_TOKEN`, plus the repository variable `DOCKER_REPOSITORY`
(the Docker Hub repository name without the username). `DOCKERHUB_TOKEN` must be a Docker Hub access token with
permission to push images. The disabled GitOps steps do not require `DEPLOY_TOKEN`.

## Tests

```sh
pytest                                                                             # SQLite, no setup
pytest tests/unit                                                                  # unit tests only, under a second
TEST_DATABASE_URL=postgresql+psycopg2://postgres:<password>@localhost:5432/postgres pytest   # PostgreSQL
```

There are two kinds of test:

- **Unit tests** (`tests/unit/`) check one function at a time, with no database and no signed-in retailer. They cover:
  - request parsing, timestamps and JSON output;
  - Export My Data's sections and timestamp cells;
  - error responses;
  - the status mapping, which runs its CASE expressions on in-memory SQLite;
  - field validation, the catalogue's ordering rules and the invoice tax rate;
  - sending email (SMTP with each `MAIL_SMTP_SECURITY`, the log and the in-memory outbox; the SMTP server is a stand-in);
  - the app factory and its settings.

  Where a test needs Flask, it uses a bare app, not `create_app()` with a database.
- **API tests** (`tests/test_*.py`) call the routes through Flask's test client against a database, as described below. Email goes to an in-memory outbox (`app.extensions["mail_outbox"]`, `MAIL_BACKEND=memory`), so a test reads the code from the email it was sent. The `make_retailer` and `retailer` fixtures register, verify the email that way, then sign in. `tests/test_email_verification.py` covers verification and password reset, and `tests/test_privacy_consent.py` the consent registration keeps. `tests/test_export.py` covers Export My Data: every sheet's columns and rows, choosing sections, timestamps, and that no other retailer's data and nothing secret is in it. `tests/test_delete_my_data.py` covers Delete My Data:
  - the refusals, which change nothing in the database;
  - afterwards, every token and route refused, and the old email and password refused like an unknown email, while the email can register again;
  - the retailers row keeping only the buyer's identity, and no trace of the email, phone, contact person, location phone or logo in any column of any table (it searches them all);
  - carts, locations, connections, sessions and codes gone, Placed orders cancelled, everything else the supplier keeps unchanged and still readable;
  - another retailer's data untouched, and the statement count.

  `tests/test_notifications.py` covers notifications: the list's JSON, which invoices and orders it holds and their texts, newest first and at most 50 (each kind read only as far as the list can reach), the read marker (never back, never past now, NULL meaning since the account was created), clearing (what is cleared is no longer listed and is read, what comes after is listed, the cleared marker never goes back nor takes the read marker back, the newest 50 after clearing, Delete My Data erasing it), the 400s, and the rows checkout and accepting an invoice add for the supplier (none when they fail).

  `tests/test_query_counts.py` counts the SQL statements a request sends: the lists (carts, orders, invoices, connections, notifications, locations, the catalogue and its categories), a cart, an order and an invoice, Export My Data and emptying a cart cost the same however many rows they touch, and a signed-in request checks its session and loads the retailer in one statement.

- **Without `TEST_DATABASE_URL`**, the tests run on in-memory SQLite in a few seconds. The `retailer` and `supplier` schemas are attached databases, and the views come from `02_supplier_access.sql`. This checks behaviour, not permissions.
- The tests create the stand-in supplier tables in a `supplier` schema of their own test database, with the views in its `public`, so your real data is never involved.
- **With `TEST_DATABASE_URL`** (an admin URL for any database on the server, such as your Docker Postgres), the tests leave that database alone. They create and use their own database, `retailer_service_test`, where each test:
  - recreates both schemas;
  - runs `01`, the stand-in supplier tables, `02` and the Alembic migration;
  - calls the API as a login that has only the scripted grants.

  This is the run that proves the grants are enough. Four tests run only here. Each downgrades, adds a retailer and upgrades again: from migration 0004, to check that 0005 marks existing retailers verified; from 0005, to check that 0006 leaves them with no privacy policy version and `marketing_opt_in` false; from 0006, to check that 0007 leaves them live (`deleted_at` NULL); and from 0008, to check that 0009 sets their notifications read marker to the migration's time. It takes about 35 seconds. The tests use a separate `retailer_svc_test` login, so a real `retailer_svc` is never touched.

`tests/supplier_standin.py` mirrors the columns of the supplier service's models. Update it when those change.

## Deploying on AWS

- **Where it runs:** the service on EKS; PostgreSQL on RDS in private subnets, reachable on 5432 only from the cluster's security group. The WinUI app reaches the service through an HTTPS load balancer (ALB with an ACM certificate).
- **Secrets:** `DATABASE_URL`, `JWT_SECRET_KEY` and `MAIL_SMTP_PASSWORD` from Secrets Manager (for example via External Secrets), never baked into the image.
  - RDS for PostgreSQL 15+ requires TLS. Add `?sslmode=verify-full&sslrootcert=/path/to/global-bundle.pem` to `DATABASE_URL`.
- **Email:** set `MAIL_SMTP_HOST` and `MAIL_FROM`, for example Amazon SES's SMTP interface (`email-smtp.<region>.amazonaws.com`, port 587, `starttls`, SES SMTP credentials as `MAIL_SMTP_USERNAME` and `MAIL_SMTP_PASSWORD`, and a sender SES has verified). Without `MAIL_SMTP_HOST`, codes are written to the pod logs instead, and new retailers can't finish registering on their own.
- **Migrations:** run `flask --app wsgi db upgrade` as a Kubernetes Job before each rollout, not on every pod start. `flask --app wsgi db upgrade --sql` prints the SQL for review first.
- **Tokens:** give this service its own `JWT_SECRET_KEY`. Tokens carry `aud=retailer-portal` and `iss=retailer-service`, and tokens with any other audience or issuer are rejected. A supplier-portal token is refused even if the two services ever share a key. Changing the key invalidates every access token but no refresh token. To sign everyone out, also clear `retailer.refresh_tokens`. It also makes every emailed code that hasn't been used yet stop working (their stored hashes are keyed with it); retailers ask for a new one.
