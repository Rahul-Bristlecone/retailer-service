from datetime import date

from flask import request

from retailer_service.common.errors import ApiError

MAX_PAGE_SIZE = 100
# Far past any list's end, and small enough that its offset is still a number the database takes (page=10**20 would be
# a 500 rather than an empty page).
MAX_PAGE = 1_000_000
_MAX_ID = 2**31 - 1


def json_body() -> dict:
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "Invalid request", "The request body is missing.")
    return body


def text_field(body: dict, name: str) -> str:
    value = body.get(name)
    return value.strip() if isinstance(value, str) else ""


def int_field(body: dict, name: str):
    value = body.get(name)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def parse_id(value) -> int | None:
    """IDs travel as strings; anything that is not a positive int4 matches nothing."""
    text = str(value).strip() if value is not None else ""
    if not (text.isascii() and text.isdigit()):
        return None
    number = int(text)
    return number if 0 < number <= _MAX_ID else None


def query_date(name: str) -> date | None:
    """A calendar day from the query string ("2026-11-04"); None when it isn't given. 400 when it isn't a day."""
    value = (request.args.get(name) or "").strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ApiError(400, "Invalid date", f"{name}: enter a valid date.") from None


def page_args(default_size: int) -> tuple[int, int]:
    page = request.args.get("page", type=int) or 1
    size = request.args.get("pageSize", type=int) or default_size
    return min(max(1, page), MAX_PAGE), min(max(1, size), MAX_PAGE_SIZE)


def paged(items: list, page: int, page_size: int, total: int) -> dict:
    return {"items": items, "page": page, "pageSize": page_size, "totalCount": total}


def contains_pattern(text: str) -> str:
    """ILIKE pattern for a substring search, with the user's % and _ taken literally (escape character \\)."""
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"
