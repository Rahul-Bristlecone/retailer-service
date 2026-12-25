import json
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from retailer_service.common.clock import as_utc, supplier_timestamp, to_utc_iso, utcnow

IST = timezone(timedelta(hours=5, minutes=30))


def test_utcnow_is_aware_utc():
    assert utcnow().utcoffset() == timedelta(0)


def test_as_utc_reads_naive_values_as_utc():
    result = as_utc(datetime(2026, 11, 5, 10, 0))

    assert result == datetime(2026, 11, 5, 10, 0, tzinfo=UTC)
    assert result.tzinfo is UTC


def test_as_utc_converts_other_offsets():
    result = as_utc(datetime(2026, 11, 5, 3, 0, tzinfo=IST))

    assert (result.tzinfo, result.replace(tzinfo=None)) == (UTC, datetime(2026, 11, 4, 21, 30))


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (datetime(2026, 11, 5, 10, 0, tzinfo=UTC), "2026-11-05T10:00:00Z"),
        (datetime(2026, 11, 5, 15, 30, tzinfo=IST), "2026-11-05T10:00:00Z"),
        (datetime(2026, 11, 5, 10, 0, 0, 250000), "2026-11-05T10:00:00.250000Z"),
    ],
)
def test_to_utc_iso(value, text):
    assert to_utc_iso(value) == text


def test_supplier_timestamp_is_naive_utc():
    # Supplier tables use `timestamp without time zone` holding UTC; an IST morning is the previous UTC day.
    result = supplier_timestamp(datetime(2026, 11, 5, 3, 0, tzinfo=IST))

    assert result == datetime(2026, 11, 4, 21, 30)
    assert result.tzinfo is None


def test_json_writes_datetimes_as_iso_8601_utc(bare_app):
    payload = bare_app.json.dumps({"orderDate": datetime(2026, 11, 5, 15, 30, tzinfo=IST)})

    assert json.loads(payload) == {"orderDate": "2026-11-05T10:00:00Z"}


def test_json_writes_decimals_as_exact_numbers(bare_app):
    # NUMERIC(12, 2) holds at most 12 significant digits, which a float writes back exactly.
    payload = bare_app.json.dumps({"price": Decimal("38.50"), "largest": Decimal("9999999999.99")})

    assert json.loads(payload, parse_float=Decimal) == {"price": Decimal("38.5"), "largest": Decimal("9999999999.99")}


def test_json_still_refuses_unknown_types(bare_app):
    with pytest.raises(TypeError):
        bare_app.json.dumps({"value": object()})
