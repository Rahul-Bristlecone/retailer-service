"""
Delete My Data: the retailer closes the account for good (GodaamPe Privacy Policy 6.2). The app's Profile page asks
for the password, and everything happens at once, in one transaction: no grace period, no undo.

A retailer account is one business, with no staff. Deleting it:

- Closes it: deleted_at is set. Signing in answers as for an unknown email (auth/routes.py finds only live accounts),
  every access token is refused at once (extensions/jwt.py), and its refresh tokens, emailed codes and count of wrong
  connection codes are deleted.
- Erases the personal data on the retailers row: contact person and phone (empty), email (a placeholder that is no
  address, which frees the real one for a new registration), password (a hash nothing matches), logo, when the email
  was verified, the privacy policy consent, and when the account last read its notifications. The notifications
  themselves aren't stored (notifications/service.py reads them from the supplier tables), so there are none to delete.
- Deletes the business data no one else needs: carts and their items, delivery locations, supplier connections.
- Keeps the tax and accounting records, which are the supplier's records too: the orders and invoices (supplier
  tables), each order's delivery address (order_deliveries, without its phone number), invoice acceptances, and the
  buyer's identity on them in the retailers row: id, retailer code, business name, GST number and business address.
- Tells the suppliers by state: the retailer's Placed orders (supplier status Pending) are cancelled as the cancel
  endpoint cancels them, so no supplier ships to a closed account. Orders already invoiced stay as they are.

Every change is one bulk statement, a fixed number however much data there is: never a query or ORM delete per row.
"""

from sqlalchemy import delete, select, update
from werkzeug.security import check_password_hash

from retailer_service.auth.models import EmailCode, RefreshToken, Retailer
from retailer_service.auth.sessions import session_expired
from retailer_service.carts.reservations import release_holds
from retailer_service.carts.models import Cart, CartItem
from retailer_service.common.clock import utcnow
from retailer_service.common.errors import ApiError
from retailer_service.connections.models import ConnectionCodeFailures, SupplierConnection
from retailer_service.extensions.database import db
from retailer_service.locations.models import RetailerLocation
from retailer_service.orders.models import OrderDelivery
from retailer_service.orders.service import cancel_placed_orders

DELETE_FAILED = "Data not deleted"
PASSWORD_REQUIRED = "Enter your password to delete your data."
PASSWORD_INCORRECT = "The password is incorrect."

# What an erased text column holds (they are NOT NULL, and the supplier service reads them).
ERASED = ""
# Not a werkzeug hash ("method$salt$hash"), so check_password_hash is false for every password.
UNUSABLE_PASSWORD_HASH = "!"
# .invalid is reserved (RFC 2606), and registration refuses it (auth/validation.py check_email).
DELETED_EMAIL_DOMAIN = "deleted.invalid"

# The statements' own changes are all there is to keep in step: the request ends with the commit, which expires
# everything the session holds.
_BULK = {"synchronize_session": False}


def deleted_email(retailer_id: int) -> str:
    """What replaces a deleted account's email: unique (by id, under the unique index on lower(email)), and never a
    real address."""
    return f"deleted-{retailer_id}@{DELETED_EMAIL_DOMAIN}"


def confirm_password(retailer: Retailer, password) -> None:
    """The retailer confirms who they are with the password, as it was typed (passwords aren't trimmed)."""
    if not isinstance(password, str) or not password.strip():
        raise ApiError(400, DELETE_FAILED, PASSWORD_REQUIRED)
    if not check_password_hash(retailer.password_hash, password):
        raise ApiError(400, DELETE_FAILED, PASSWORD_INCORRECT)


def delete_account(retailer_id: int) -> None:
    """Deletes the retailer's account and data as the module says, and commits."""
    # The retailer row's lock makes a second delete of the same account wait, then find it deleted. It is the lock
    # that sending a code and changing locations take too.
    deleted_at = db.session.scalar(select(Retailer.deleted_at).where(Retailer.id == retailer_id).with_for_update())
    if deleted_at is not None:
        raise session_expired()

    # Carts before orders, their rows locked first: a checkout holding one finishes first and its order is cancelled
    # below; a later one finds its cart gone. PostgreSQL deletes the items with their cart too; SQLite needs them first.
    carts = select(Cart.id).where(Cart.retailer_id == retailer_id)
    db.session.execute(carts.with_for_update())
    release_holds(retailer_id)
    db.session.execute(delete(CartItem).where(CartItem.cart_id.in_(carts)), execution_options=_BULK)
    db.session.execute(delete(Cart).where(Cart.retailer_id == retailer_id), execution_options=_BULK)

    cancel_placed_orders(retailer_id)
    # The supplier's Retailers list, dashboard and price-group counts stop showing the account, and it can't be
    # activated or have an offline ledger account linked to it. Its orders, invoices and online ledger account read the
    # retailers row by id, not the connection, so they keep working.
    db.session.execute(
        delete(SupplierConnection).where(SupplierConnection.retailer_id == retailer_id), execution_options=_BULK
    )

    # Each order keeps the address it was delivered to: the ship-to on its invoice. The phone number isn't part of
    # that record, and the location it was copied from is about to go (the foreign key would clear location_id on
    # PostgreSQL; SQLite needs it here).
    db.session.execute(
        update(OrderDelivery).where(OrderDelivery.retailer_id == retailer_id).values(location_id=None, phone=ERASED),
        execution_options=_BULK,
    )
    db.session.execute(
        delete(RetailerLocation).where(RetailerLocation.retailer_id == retailer_id), execution_options=_BULK
    )

    # Every session, emailed code and count of wrong connection codes. The access tokens still out there are refused by
    # deleted_at (extensions/jwt.py).
    db.session.execute(delete(RefreshToken).where(RefreshToken.retailer_id == retailer_id), execution_options=_BULK)
    db.session.execute(delete(EmailCode).where(EmailCode.retailer_id == retailer_id), execution_options=_BULK)
    db.session.execute(
        delete(ConnectionCodeFailures).where(ConnectionCodeFailures.retailer_id == retailer_id), execution_options=_BULK
    )

    db.session.execute(
        update(Retailer)
        .where(Retailer.id == retailer_id)
        .values(
            deleted_at=utcnow(),
            email=deleted_email(retailer_id),
            contact_person=ERASED,
            phone=ERASED,
            password_hash=UNUSABLE_PASSWORD_HASH,
            logo=None,
            logo_content_type=None,
            email_verified_at=None,
            billing_started_at=None,
            privacy_policy_version=None,
            privacy_policy_accepted_at=None,
            marketing_opt_in=False,
            notifications_read_at=None,
            notifications_cleared_at=None,
        ),
        execution_options=_BULK,
    )
    db.session.commit()
