from datetime import UTC, datetime


def utcnow() -> datetime:
    return datetime.now(UTC)


def supplier_timestamp(value: datetime) -> datetime:
    """Supplier tables use `timestamp without time zone` holding UTC, so they get naive UTC values."""
    return value.astimezone(UTC).replace(tzinfo=None)


def as_utc(value: datetime) -> datetime:
    """Aware UTC. Naive values are already UTC: supplier tables hold them, and SQLite returns every timestamp that way."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def to_utc_iso(value: datetime) -> str:
    """ISO 8601 in UTC with a Z suffix."""
    return as_utc(value).isoformat().replace("+00:00", "Z")
