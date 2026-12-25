from datetime import UTC, datetime, timedelta, timezone

import pytest

from retailer_service.common.errors import ApiError
from retailer_service.export.service import SECTIONS, parse_sections, timestamp_cell

IST = timezone(timedelta(hours=5, minutes=30))


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (datetime(2026, 11, 23, 9, 30, 15, tzinfo=UTC), "2026-11-23 09:30:15"),
        # Seconds are cut, never rounded up into the next second.
        (datetime(2026, 12, 31, 23, 59, 59, 999999, tzinfo=UTC), "2026-12-31 23:59:59"),
        # Naive values are UTC: supplier tables hold them, and SQLite returns every timestamp that way.
        (datetime(2026, 1, 2, 3, 4, 5, 678901), "2026-01-02 03:04:05"),
        # Other offsets are converted, across midnight too.
        (datetime(2026, 11, 24, 3, 0, tzinfo=IST), "2026-11-23 21:30:00"),
        (None, None),
    ],
)
def test_timestamps_are_written_in_utc_to_the_second(value, text):
    assert timestamp_cell(value) == text


def test_the_sections_in_the_order_of_the_export():
    assert list(SECTIONS) == ["account", "locations", "suppliers", "orders", "invoices", "carts"]


@pytest.mark.parametrize(
    ("text", "sections"),
    [
        (None, list(SECTIONS)),
        ("", list(SECTIONS)),
        (" , ,", list(SECTIONS)),
        ("carts", ["carts"]),
        ("carts,account,carts", ["account", "carts"]),
        ("\torders ,  invoices\n", ["orders", "invoices"]),
    ],
)
def test_parse_sections(text, sections):
    assert parse_sections(text) == sections


@pytest.mark.parametrize(
    ("text", "unknown"),
    [("everything", "everything"), ("orders, Carts", "Carts"), ("x,y", "x"), ("account orders", "account orders")],
)
def test_parse_sections_refuses_an_unknown_id(text, unknown):
    with pytest.raises(ApiError) as refused:
        parse_sections(text)

    assert (refused.value.status, refused.value.title, refused.value.detail) == (
        400,
        "Export failed",
        f"Unknown export section: {unknown}.",
    )
