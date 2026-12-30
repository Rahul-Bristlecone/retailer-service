from retailer_service.common.base_model import BaseModel
from retailer_service.extensions.database import db


class Retailer(BaseModel):
    __tablename__ = "retailers"

    id = db.Column(db.Integer, primary_key=True)
    # RTL-000001, assigned from the id in the same transaction as the insert.
    retailer_code = db.Column(db.String(16), nullable=True, unique=True)
    business_name = db.Column(db.String(120), nullable=False)
    contact_person = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(254), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    phone = db.Column(db.String(20), nullable=False)
    address = db.Column(db.String(500), nullable=False)
    city = db.Column(db.String(100), nullable=False)
    state = db.Column(db.String(100), nullable=False)
    country = db.Column(db.String(100), nullable=False)
    postal_code = db.Column(db.String(10), nullable=False)
    gst_number = db.Column(db.String(15), nullable=True)
    # The business's logo (PNG or JPEG, at most LOGO_MAX_BYTES), uploaded at registration and changed or removed from
    # Profile (PUT/DELETE /api/retailers/me/logo). Deferred: the retailer is loaded on every request, and only
    # GET /api/retailers/me/logo needs the image.
    logo = db.deferred(db.Column(db.LargeBinary, nullable=True))
    logo_content_type = db.Column(db.String(20), nullable=True)
    # When the retailer proved they own the email address with an emailed code. NULL while the registration is
    # pending: sign-in is refused until then. Accounts from before migration 0005 count as verified.
    billing_started_at = db.Column(db.DateTime(timezone=True), nullable=True)
    email_verified_at = db.Column(db.DateTime(timezone=True), nullable=True)
    # Consent given when registering (auth/validation.py read_consent): the version of the GodaamPe Privacy Policy the
    # person accepted, when, and whether they want promotional offers and new product launches. Registering again
    # before verifying replaces all three. Accounts from before migration 0006 have no version or time, and false.
    # No response carries them, and no other service is granted them.
    privacy_policy_version = db.Column(db.String(32), nullable=True)
    privacy_policy_accepted_at = db.Column(db.DateTime(timezone=True), nullable=True)
    marketing_opt_in = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    # When the retailer deleted the account (Delete My Data, deletion/service.py). NULL for a live account. A deleted
    # account is closed for good: it can't sign in, its tokens are refused, and the row keeps only the buyer's identity
    # on the orders and invoices the supplier keeps (id, retailer code, business name, GST number, business address).
    deleted_at = db.Column(db.DateTime(timezone=True), nullable=True)
    # The account's read marker on the Notifications page (notifications/service.py, migration 0009): the
    # notifications after it are unread. NULL until the retailer first opens the page, meaning since the account was
    # created (created_at). It only moves forward.
    notifications_read_at = db.Column(db.DateTime(timezone=True), nullable=True)
    # The account's cleared marker on the Notifications page (Clear All, notifications/service.py, migration 0010): the
    # notifications up to it are no longer listed. NULL means nothing has been cleared. It only moves forward.
    notifications_cleared_at = db.Column(db.DateTime(timezone=True), nullable=True)


# Emails are compared case-insensitively, so uniqueness is too.
db.Index("ux_retailers_email_lower", db.func.lower(Retailer.email), unique=True)


class RefreshToken(BaseModel):
    """One refresh token, stored as its SHA-256 digest (see auth/sessions.py). It can be exchanged once."""

    __tablename__ = "refresh_tokens"

    id = db.Column(db.Integer, primary_key=True)
    retailer_id = db.Column(
        db.Integer, db.ForeignKey("retailer.retailers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # One sign-in on one device. Every token that rotation produces from that sign-in shares it.
    session_id = db.Column(db.String(32), nullable=False, index=True)
    token_hash = db.Column(db.String(64), nullable=False, unique=True)
    expires_at = db.Column(db.DateTime(timezone=True), nullable=False)
    # When it was exchanged for the next token. Presenting it again means it was copied.
    used_at = db.Column(db.DateTime(timezone=True), nullable=True)
    # Set on every token of the session when the session ends: sign-out, password change elsewhere, or reuse.
    revoked_at = db.Column(db.DateTime(timezone=True), nullable=True)


class EmailCode(BaseModel):
    """A 6-digit code emailed to the retailer, stored only as an HMAC (see auth/email_codes.py).

    One live code per retailer and purpose ("verify" or "reset"): sending another replaces it. created_at is when it
    was sent, which the resend cooldown is measured from.
    """

    __tablename__ = "email_codes"
    __table_args__ = (db.UniqueConstraint("retailer_id", "purpose"),)

    id = db.Column(db.Integer, primary_key=True)
    retailer_id = db.Column(db.Integer, db.ForeignKey("retailer.retailers.id", ondelete="CASCADE"), nullable=False)
    purpose = db.Column(db.String(16), nullable=False)
    code_hash = db.Column(db.String(64), nullable=False)
    # Wrong guesses so far. At EMAIL_CODE_MAX_ATTEMPTS the code stops working, even if right.
    attempts = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    expires_at = db.Column(db.DateTime(timezone=True), nullable=False)
