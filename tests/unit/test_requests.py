import pytest
from flask.json.provider import DefaultJSONProvider
from sqlalchemy import create_engine, literal, select

from retailer_service.common.errors import ApiError
from retailer_service.common.requests import (
    MAX_PAGE,
    MAX_PAGE_SIZE,
    contains_pattern,
    int_field,
    json_body,
    page_args,
    paged,
    parse_id,
    text_field,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1", 1),
        (" 42 ", 42),
        (7, 7),
        ("2147483647", 2147483647),
        ("0", None),
        ("-1", None),
        ("+1", None),
        # One past the largest int4: PostgreSQL would reject it rather than find nothing.
        ("2147483648", None),
        ("1.5", None),
        ("1e3", None),
        ("abc", None),
        ("", None),
        ("   ", None),
        (None, None),
        # Arabic-Indic digits pass str.isdigit() but are not an id.
        ("١٢", None),
        (True, None),
    ],
)
def test_parse_id(value, expected):
    assert parse_id(value) == expected


def test_text_field_trims_strings_and_ignores_other_types():
    body = {"name": "  Asha  ", "count": 3, "nothing": None, "list": ["a"]}

    assert text_field(body, "name") == "Asha"
    assert text_field(body, "count") == ""
    assert text_field(body, "nothing") == ""
    assert text_field(body, "list") == ""
    assert text_field(body, "absent") == ""


@pytest.mark.parametrize(
    ("value", "expected"),
    [(3, 3), (0, 0), (-2, -2), (True, None), (False, None), (2.0, None), ("3", None), (None, None)],
)
def test_int_field_accepts_only_integers(value, expected):
    assert int_field({"quantity": value}, "quantity") == expected


@pytest.mark.parametrize(
    ("text", "pattern"),
    [
        ("limca", "%limca%"),
        ("50%", "%50\\%%"),
        ("a_b", "%a\\_b%"),
        ("c:\\x", "%c:\\\\x%"),
    ],
)
def test_contains_pattern_escapes_wildcards(text, pattern):
    assert contains_pattern(text) == pattern


@pytest.mark.parametrize(
    ("value", "search", "matches"),
    [
        ("Sale 50% off", "50%", True),
        ("Sale 500 off", "50%", False),
        ("ORD_000001", "D_0", True),
        ("ORDX000001", "D_0", False),
        ("Limca 750ml", "LIMCA", True),
    ],
)
def test_contains_pattern_matches_the_text_literally(value, search, matches):
    with create_engine("sqlite://").connect() as conn:
        # SQLite answers 1 or 0.
        assert bool(conn.scalar(select(literal(value).ilike(contains_pattern(search), escape="\\")))) is matches


def test_paged():
    assert paged(["a", "b"], 2, 10, 12) == {"items": ["a", "b"], "page": 2, "pageSize": 10, "totalCount": 12}


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("", (1, 20)),
        ("?page=3&pageSize=5", (3, 5)),
        ("?page=0&pageSize=0", (1, 20)),
        ("?page=-2&pageSize=-5", (1, 1)),
        (f"?pageSize={MAX_PAGE_SIZE + 1}", (1, MAX_PAGE_SIZE)),
        ("?page=abc&pageSize=xyz", (1, 20)),
        ("?page=100000000000000000000", (MAX_PAGE, 20)),
    ],
)
def test_page_args(bare_app, query, expected):
    with bare_app.test_request_context(f"/api/orders{query}"):
        assert page_args(default_size=20) == expected


@pytest.mark.parametrize(
    "request_body",
    [
        {},
        {"data": "{not json", "content_type": "application/json"},
        {"json": [1, 2]},
        {"json": "text"},
    ],
)
def test_json_body_requires_a_json_object(bare_app, request_body):
    with bare_app.test_request_context("/", method="POST", **request_body), pytest.raises(ApiError) as error:
        json_body()

    assert (error.value.status, error.value.detail) == (400, "The request body is missing.")


def test_json_parser_recursion_error_is_no_body(bare_app, monkeypatch):
    """A parser RecursionError is treated as an unreadable body, independent of Python's nesting limit."""

    def raise_recursion_error(self, data, **kwargs):
        raise RecursionError

    with monkeypatch.context() as patch:
        patch.setattr(DefaultJSONProvider, "loads", raise_recursion_error)
        with bare_app.test_request_context("/", method="POST", data="{}", content_type="application/json"):
            with pytest.raises(ApiError) as error:
                json_body()

    assert (error.value.status, error.value.detail) == (400, "The request body is missing.")


def test_json_body_returns_the_object(bare_app):
    with bare_app.test_request_context("/", method="POST", json={"quantity": 2}):
        assert json_body() == {"quantity": 2}
