from flask import Flask

from retailer_service.config import Config
from retailer_service.common.errors import register_error_handlers
from retailer_service.common.json import ApiJSONProvider
from retailer_service.common.mail import configure_mail
from retailer_service.extensions.database import db, migrate
from retailer_service.extensions.jwt import jwt
from retailer_service.supplier_tables import SUPPLIER_SCHEMA


def create_app(overrides: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.config.from_object(Config)
    if overrides:
        app.config.update(overrides)
    for key in ("SQLALCHEMY_DATABASE_URI", "JWT_SECRET_KEY"):
        if not app.config.get(key):
            raise RuntimeError(f"{key} is not set. See .env.example.")
    configure_mail(app)

    if app.config["SUPPLIER_SCHEMA"] != SUPPLIER_SCHEMA:
        engine_options = dict(app.config["SQLALCHEMY_ENGINE_OPTIONS"])
        engine_options["execution_options"] = {"schema_translate_map": {SUPPLIER_SCHEMA: app.config["SUPPLIER_SCHEMA"]}}
        app.config["SQLALCHEMY_ENGINE_OPTIONS"] = engine_options

    app.json = ApiJSONProvider(app)
    db.init_app(app)
    migrate.init_app(app, db)
    jwt.init_app(app)
    register_error_handlers(app)

    from retailer_service.auth.routes import bp as auth_bp
    from retailer_service.balances.routes import bp as balances_bp
    from retailer_service.carts.routes import bp as carts_bp
    from retailer_service.catalogue.routes import bp as catalogue_bp
    from retailer_service.connections.routes import bp as connections_bp
    from retailer_service.deletion.routes import bp as deletion_bp
    from retailer_service.export.routes import bp as export_bp
    from retailer_service.invoices.routes import bp as invoices_bp
    from retailer_service.locations.routes import bp as locations_bp
    from retailer_service.notifications.routes import bp as notifications_bp
    from retailer_service.orders.routes import bp as orders_bp

    for blueprint in (
        auth_bp, connections_bp, locations_bp, catalogue_bp, carts_bp, orders_bp, invoices_bp, balances_bp, export_bp,
        deletion_bp, notifications_bp,
    ):
        app.register_blueprint(blueprint)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    return app
