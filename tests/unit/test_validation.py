import pytest

from retailer_service.auth.validation import (
    PASSWORD_MESSAGE,
    check_address,
    check_email,
    check_password,
    check_phone,
    read_profile,
    read_text_fields,
)
from retailer_service.common.errors import ApiError

TITLE = "Profile not saved"

PROFILE = {
    "businessName": "  Sharma Kirana Store ",
    "contactPerson": "Asha Sharma",
    "phone": "+91 98765 43210",
    "address": "12 MG Road",
    "city": "Pune",
    "state": "Maharashtra",
    "country": "India",
    "postalCode": "411001",
    "gstNumber": "27abcde1234f1z5",
}


def _error(call, *args) -> ApiError:
    with pytest.raises(ApiError) as error:
        call(*args)
    return error.value


def test_read_profile_trims_and_maps_fields_to_model_attributes():
    values = read_profile({**PROFILE, "email": "not-a-profile-field@example.com"}, TITLE)

    assert values == {
        "business_name": "Sharma Kirana Store",
        "contact_person": "Asha Sharma",
        "phone": "+91 98765 43210",
        "address": "12 MG Road",
        "city": "Pune",
        "state": "Maharashtra",
        "country": "India",
        "postal_code": "411001",
        "gst_number": "27ABCDE1234F1Z5",
    }


@pytest.mark.parametrize(
    ("field", "value", "detail"),
    [
        ("businessName", "   ", "Business name is required."),
        ("businessName", "x" * 121, "Business name must be 120 characters or fewer."),
        ("contactPerson", None, "Contact person is required."),
        # The 13th character is the entity number: 1-9 or a letter, never 0.
        ("gstNumber", "27ABCDE1234F0Z5", "The GST number is not a valid GSTIN."),
        ("gstNumber", "27ABCDE1234F1X5", "The GST number is not a valid GSTIN."),
        ("phone", "98765-ABCDE", "Enter a valid phone number."),
        ("postalCode", "41100!", "Enter a valid postal code."),
    ],
)
def test_read_profile_rejects_invalid_fields(field, value, detail):
    error = _error(read_profile, {**PROFILE, field: value}, TITLE)

    assert (error.status, error.title, error.detail) == (400, TITLE, detail)


@pytest.mark.parametrize("value", [None, "", "   "])
def test_the_gst_number_is_optional_and_blank_is_none(value):
    body = {**PROFILE, "gstNumber": value}

    assert read_profile(body, TITLE)["gst_number"] is None
    assert read_profile({k: v for k, v in PROFILE.items() if k != "gstNumber"}, TITLE)["gst_number"] is None


def test_a_gst_number_is_upper_cased():
    assert read_profile({**PROFILE, "gstNumber": " 27abcde1234f1z5 "}, TITLE)["gst_number"] == "27ABCDE1234F1Z5"


def test_text_fields_are_required_unless_optional_but_always_limited():
    fields = (("phone", "phone", "Phone number", 20),)

    assert read_text_fields({}, fields, TITLE, optional=("phone",)) == {"phone": ""}
    assert _error(read_text_fields, {}, fields, TITLE).detail == "Phone number is required."
    too_long = _error(read_text_fields, {"phone": "1" * 21}, fields, TITLE, ("phone",))
    assert too_long.detail == "Phone number must be 20 characters or fewer."


@pytest.mark.parametrize("phone", ["+91 98765 43210", "9876543210", "020-2612-3456"])
def test_valid_phone_numbers(phone):
    check_phone(phone, TITLE)


@pytest.mark.parametrize(
    "phone", ["12345678", "-9876543210", "+91 (98765) 43210", "98765 43210 ext 5", "+91 98765 43210 9876"]
)
def test_invalid_phone_numbers(phone):
    assert _error(check_phone, phone, TITLE).detail == "Enter a valid phone number."


@pytest.mark.parametrize("postal_code", ["411001", "SW1A 1AA", "12-345"])
def test_valid_postal_codes(postal_code):
    check_address({"postal_code": postal_code}, TITLE)


@pytest.mark.parametrize("postal_code", ["12", "12345678901", "411#01"])
def test_invalid_postal_codes(postal_code):
    assert _error(check_address, {"postal_code": postal_code}, TITLE).detail == "Enter a valid postal code."


@pytest.mark.parametrize("email", ["asha@kirana.example", "a.b+orders@shop.co.in", "a" * 239 + "@kirana.example"])
def test_valid_emails(email):
    check_email(email, TITLE)


@pytest.mark.parametrize(
    ("email", "detail"),
    [
        ("", "Email is required."),
        ("not-an-email", "Enter a valid email address."),
        ("asha@kirana", "Enter a valid email address."),
        ("asha sharma@kirana.example", "Enter a valid email address."),
        ("asha@@kirana.example", "Enter a valid email address."),
        # 255 characters: one over the limit.
        ("a" * 240 + "@kirana.example", "Enter a valid email address."),
        # The reserved .invalid domain, where a deleted account's placeholder email is (Delete My Data).
        ("deleted-7@deleted.invalid", "Enter a valid email address."),
        ("asha@kirana.INVALID", "Enter a valid email address."),
    ],
)
def test_invalid_emails(email, detail):
    assert _error(check_email, email, TITLE).detail == detail


@pytest.mark.parametrize("password", ["Secret12", "A much longer passphrase 9"])
def test_valid_passwords(password):
    check_password(password, TITLE)


@pytest.mark.parametrize("password", [None, 12345678, "", "Secret1", "secret123", "SECRET123", "SecretPass"])
def test_invalid_passwords(password):
    assert _error(check_password, password, TITLE).detail == PASSWORD_MESSAGE
