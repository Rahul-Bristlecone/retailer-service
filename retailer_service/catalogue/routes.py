from flask import Blueprint, request
from flask_jwt_extended import current_user, jwt_required
from sqlalchemy import func, or_, select

from retailer_service.catalogue.queries import orderable, stock_query, to_catalogue_product, visible_products
from retailer_service.common.queries import page_rows
from retailer_service.common.requests import contains_pattern, page_args, paged
from retailer_service.connections.models import ConnectionStatus, SupplierConnection
from retailer_service.connections.service import require_active_connection
from retailer_service.extensions.database import db
from retailer_service.supplier_tables import products, supplier_directory

bp = Blueprint("catalogue", __name__)


@bp.get("/api/retailers/me/suppliers/by-product")
@jwt_required()
def suppliers_by_product():
    """One ID per connected supplier, regardless of how many products match."""
    term = request.args.get("search", "").strip()
    if not term:
        return []

    matching = select(products.c.supplier_id).where(
        *visible_products(current_user.id),
        products.c.product_name.ilike(contains_pattern(term), escape="\\"),
    )
    ids = db.session.scalars(
        select(SupplierConnection.supplier_id)
        .join(supplier_directory, supplier_directory.c.supplier_id == SupplierConnection.supplier_id)
        .where(
            SupplierConnection.retailer_id == current_user.id,
            SupplierConnection.status == ConnectionStatus.ACTIVE,
            SupplierConnection.supplier_id.in_(matching),
        )
        .order_by(supplier_directory.c.supplier_name)
    )
    return [str(supplier_id) for supplier_id in ids]


@bp.get("/api/suppliers/<supplier_id>/catalogue")
@jwt_required()
def get_catalogue(supplier_id):
    supplier_id = require_active_connection(current_user.id, supplier_id)
    page, page_size = page_args(default_size=25)

    query = stock_query().where(*orderable(current_user.id, supplier_id))
    search = (request.args.get("search") or "").strip()
    if search:
        pattern = contains_pattern(search)
        query = query.where(
            or_(
                products.c.product_name.ilike(pattern, escape="\\"),
                products.c.product_code.ilike(pattern, escape="\\"),
                products.c.description.ilike(pattern, escape="\\"),
            )
        )
    category = (request.args.get("category") or "").strip()
    if category:
        # Both sides lowered by the database: Python's lower() and the database's can differ outside A to Z (SQLite's, or
        # PostgreSQL's under the C collation, leave É as it is), and then a category's own name found nothing.
        query = query.where(func.lower(products.c.category_name) == func.lower(category))

    rows, total = page_rows(
        query.order_by(products.c.category_name.nulls_last(), products.c.product_name, products.c.product_id),
        page, page_size,
    )
    return paged([to_catalogue_product(row) for row in rows], page, page_size, total)


@bp.get("/api/suppliers/<supplier_id>/catalogue/categories")
@jwt_required()
def get_categories(supplier_id):
    supplier_id = require_active_connection(current_user.id, supplier_id)
    names = db.session.scalars(
        select(products.c.category_name)
        .where(*orderable(current_user.id, supplier_id), products.c.category_name.is_not(None))
        .distinct()
        .order_by(products.c.category_name)
    ).all()
    return list(names)
