from decimal import Decimal

import pytest

from retailer_service.invoices.lines import tax_rate


@pytest.mark.parametrize(
    ("subtotal", "tax", "rate"),
    [
        ("1000.00", "180.00", "0.1800"),
        ("1000.00", "50.00", "0.0500"),
        # Invoices store rounded amounts, so the rate is rounded back to four places.
        ("123.45", "22.22", "0.1800"),
        ("300.00", "54.03", "0.1801"),
    ],
)
def test_tax_rate_is_derived_from_the_amounts(subtotal, tax, rate):
    result = tax_rate(Decimal(subtotal), Decimal(tax))

    assert result == Decimal(rate)
    assert result.as_tuple().exponent == -4


@pytest.mark.parametrize(
    ("subtotal", "tax"),
    [
        (Decimal("0.00"), Decimal("0.00")),
        (Decimal("0.00"), Decimal("18.00")),
        (Decimal("100.00"), Decimal("0.00")),
        (None, None),
        (Decimal("100.00"), None),
        (None, Decimal("18.00")),
    ],
)
def test_tax_rate_is_zero_without_both_amounts(subtotal, tax):
    assert tax_rate(subtotal, tax) == 0
