from sqlalchemy import func, select

from retailer_service.extensions.database import db


def page_rows(query, page: int, page_size: int, *, count_from=None):
    """Read one extra row so a complete page needs no separate count, even when it is exactly full."""
    offset = (page - 1) * page_size
    rows = db.session.execute(query.limit(page_size + 1).offset(offset)).all()
    if len(rows) <= page_size and (rows or offset == 0):
        return rows, offset + len(rows)

    # There are more rows, or the requested page is past the end. Only then is a count necessary.
    base = query.order_by(None) if count_from is None else count_from
    total = db.session.scalar(select(func.count()).select_from(base.subquery()))
    return rows[:page_size], total
