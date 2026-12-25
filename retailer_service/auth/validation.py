"""Same rules as the client's ValidationPatterns and RegisterViewModel, enforced again here."""

import base64
import binascii
import re

from retailer_service.common.errors import ApiError
from retailer_service.common.requests import text_field

GST_NUMBER = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
PHONE = re.compile(r"^\+?[0-9][0-9 \-]{8,15}$")
POSTAL_CODE = re.compile(r"^[A-Za-z0-9 \-]{3,10}$")
PASSWORD = re.compile(r"^(?=.*[a-z])(?=.*[A-Z])(?=.*\d).{8,}$")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

LOGO_NOT_AN_IMAGE = "The logo must be a PNG or JPEG image."
LOGO_NOT_BASE64 = "The logo could not be read: its data is not valid base64."
# The first bytes of each accepted image format. The content type must match them.
LOGO_SIGNATURES = {
    "image/png": b"\x89PNG\r\n\x1a\n",
    "image/jpeg": b"\xff\xd8\xff",
}

PASSWORD_MESSAGE = "Password must be at least 8 characters and include upper-case, lower-case and a number."

PRIVACY_POLICY_NOT_ACCEPTED = "Accept the privacy policy to register."
MARKETING_OPT_IN_NOT_BOOLEAN = "marketingOptIn must be true or false."
# The longest privacy policy version registration keeps (retailers.privacy_policy_version).
PRIVACY_POLICY_VERSION_MAX_LENGTH = 32

# (JSON field, model attribute, label, max length)
ADDRESS_FIELDS = (
    ("address", "address", "Address", 500),
    ("city", "city", "City", 100),
    ("state", "state", "State", 100),
    ("country", "country", "Country", 100),
    ("postalCode", "postal_code", "Postal code", 10),
)

# Set when registering and never changed afterwards: PUT api/retailers/me reads the other fields.
BUSINESS_NAME_LOCKED = "The business name can't be changed after registering."
_BUSINESS_NAME_FIELD = ("businessName", "business_name", "Business name", 120)

_PROFILE_FIELDS = (
    _BUSINESS_NAME_FIELD,
    ("contactPerson", "contact_person", "Contact person", 120),
    ("phone", "phone", "Phone number", 20),
    *ADDRESS_FIELDS,
    ("gstNumber", "gst_number", "GST number", 15),
)


def read_text_fields(body: dict, fields, title: str, optional: tuple = ()) -> dict:
    """Trimmed text fields as model attributes. Every field is required unless its JSON name is in optional."""
    values = {}
    for field, attribute, label, max_length in fields:
        value = text_field(body, field)
        if not value and field not in optional:
            raise ApiError(400, title, f"{label} is required.")
        if len(value) > max_length:
            raise ApiError(400, title, f"{label} must be {max_length} characters or fewer.")
        values[attribute] = value
    return values


def check_address(values: dict, title: str) -> None:
    if not POSTAL_CODE.match(values["postal_code"]):
        raise ApiError(400, title, "Enter a valid postal code.")


def check_phone(phone: str, title: str) -> None:
    if not PHONE.match(phone):
        raise ApiError(400, title, "Enter a valid phone number.")


def read_profile(body: dict, title: str, *, with_business_name: bool = True) -> dict:
    """
    Validated profile fields as model attributes. Email and retailer code are not profile fields. The GST number is
    optional (a business below the GST threshold has none): blank is stored as None, and anything else must be a GSTIN.
    Only registration sets the business name; a profile update reads the others (with_business_name=False).
    """
    fields = _PROFILE_FIELDS if with_business_name else tuple(f for f in _PROFILE_FIELDS if f != _BUSINESS_NAME_FIELD)
    values = read_text_fields(body, fields, title, optional=("gstNumber",))
    values["gst_number"] = values["gst_number"].upper() or None
    if values["gst_number"] is not None and not GST_NUMBER.match(values["gst_number"]):
        raise ApiError(400, title, "The GST number is not a valid GSTIN.")
    check_phone(values["phone"], title)
    check_address(values, title)
    return values


def check_business_name_kept(body: dict, current: str, title: str) -> None:
    """A business name sent with a profile update must be the registered one: left out, null or blank keeps it."""
    name = text_field(body, "businessName")
    if name and name != current:
        raise ApiError(400, title, BUSINESS_NAME_LOCKED)


def check_email(email: str, title: str) -> None:
    if not email:
        raise ApiError(400, title, "Email is required.")
    # .invalid is reserved (RFC 2606): no address there exists. A deleted account's email is replaced by one
    # (deletion/service.py), so refusing them keeps a registration from taking the placeholder a deletion will need.
    if len(email) > 254 or not EMAIL.match(email) or email.lower().endswith(".invalid"):
        raise ApiError(400, title, "Enter a valid email address.")


def check_password(password, title: str) -> None:
    if not isinstance(password, str) or not PASSWORD.match(password):
        raise ApiError(400, title, PASSWORD_MESSAGE)


def read_consent(body: dict, title: str) -> tuple[str, bool]:
    """Registration's consent as (privacy policy version, marketing opt-in).

    "privacyPolicyVersion" is the version of the GodaamPe Privacy Policy the person accepted in the app: required, and
    1 to 32 characters once trimmed. "marketingOptIn" (promotional offers and new product launches) is optional and
    false when absent, but must be a JSON boolean when sent: 0, 1, "true" and null are not.
    """
    version = text_field(body, "privacyPolicyVersion")
    if not version or len(version) > PRIVACY_POLICY_VERSION_MAX_LENGTH:
        raise ApiError(400, title, PRIVACY_POLICY_NOT_ACCEPTED)
    marketing_opt_in = body.get("marketingOptIn", False)
    if not isinstance(marketing_opt_in, bool):
        raise ApiError(400, title, MARKETING_OPT_IN_NOT_BOOLEAN)
    return version, marketing_opt_in


def read_logo(body: dict, title: str, max_bytes: int) -> tuple[bytes, str] | None:
    """The optional "logo": {"contentType", "data" (base64)} as (image bytes, content type); None when absent."""
    logo = body.get("logo")
    if logo is None:
        return None
    if not isinstance(logo, dict):
        raise ApiError(400, title, LOGO_NOT_AN_IMAGE)
    content_type = logo.get("contentType")
    data = logo.get("data")
    # A list or an object can't be looked up in LOGO_SIGNATURES: check the type first.
    if not isinstance(content_type, str) or content_type not in LOGO_SIGNATURES or not isinstance(data, str):
        raise ApiError(400, title, LOGO_NOT_AN_IMAGE)

    too_large = f"The logo must be {max_bytes // 1024} KB or smaller."
    # Base64 takes 4 characters for every 3 bytes: refuse an oversized logo before decoding it.
    if len(data) > (max_bytes + 2) // 3 * 4:
        raise ApiError(400, title, too_large)
    try:
        image = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise ApiError(400, title, LOGO_NOT_BASE64)
    if len(image) > max_bytes:
        raise ApiError(400, title, too_large)
    if not image.startswith(LOGO_SIGNATURES[content_type]):
        raise ApiError(400, title, LOGO_NOT_AN_IMAGE)
    return image, content_type
