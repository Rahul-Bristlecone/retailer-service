import pytest

from retailer_service import create_app
from retailer_service.config import Config

SETTINGS = {
    # Never connected to: nothing in these tests reaches the database.
    "SQLALCHEMY_DATABASE_URI": "postgresql+psycopg2://nobody@127.0.0.1:1/unused",
    "JWT_SECRET_KEY": "unit-test-secret-key-that-is-long-enough-for-hs256",
    # Fixed here, so a SUPPLIER_SCHEMA in the environment can't change the outcome.
    "SUPPLIER_SCHEMA": "supplier",
}


@pytest.mark.parametrize("missing", ["SQLALCHEMY_DATABASE_URI", "JWT_SECRET_KEY"])
def test_refuses_to_start_without_required_settings(missing):
    with pytest.raises(RuntimeError, match=f"^{missing} is not set"):
        create_app({**SETTINGS, missing: ""})


def test_health_needs_no_database_or_token():
    response = create_app(SETTINGS).test_client().get("/health")

    assert (response.status_code, response.json) == (200, {"status": "ok"})


def test_supplier_tables_follow_a_renamed_supplier_schema():
    app = create_app({**SETTINGS, "SUPPLIER_SCHEMA": "supplier_v2"})

    options = app.config["SQLALCHEMY_ENGINE_OPTIONS"]
    assert options["execution_options"] == {"schema_translate_map": {"supplier": "supplier_v2"}}
    assert options["pool_pre_ping"] is True


def test_the_default_supplier_schema_needs_no_translation():
    app = create_app({**SETTINGS, "SUPPLIER_SCHEMA": "supplier_v2"})
    default = create_app(SETTINGS)

    assert "execution_options" not in default.config["SQLALCHEMY_ENGINE_OPTIONS"]
    # The renamed app copied the shared defaults rather than changing them.
    assert "execution_options" not in Config.SQLALCHEMY_ENGINE_OPTIONS
    assert app.config["SQLALCHEMY_ENGINE_OPTIONS"] is not Config.SQLALCHEMY_ENGINE_OPTIONS


def test_tokens_are_bound_to_this_service():
    config = create_app(SETTINGS).config

    assert (config["JWT_ENCODE_AUDIENCE"], config["JWT_DECODE_AUDIENCE"]) == ("retailer-portal", "retailer-portal")
    assert (config["JWT_ENCODE_ISSUER"], config["JWT_DECODE_ISSUER"]) == ("retailer-service", "retailer-service")
    assert config["JWT_TOKEN_LOCATION"] == ["headers"]


@pytest.mark.parametrize(
    ("name", "type_", "compared"),
    [
        ("retailer", "schema", True),
        # The supplier service migrates its own tables, and public holds only the shared views.
        ("supplier", "schema", False),
        ("public", "schema", False),
        ("orders", "table", True),
    ],
)
def test_migrations_compare_only_the_retailer_schema(name, type_, compared):
    # What migrations/env.py hands Alembic.
    include_name = create_app(SETTINGS).extensions["migrate"].configure_args["include_name"]

    assert include_name(name, type_, {}) is compared


def test_alembic_keeps_its_version_table_in_the_retailer_schema():
    assert create_app(SETTINGS).extensions["migrate"].configure_args["version_table_schema"] == "retailer"


def test_email_goes_to_the_log_until_an_smtp_host_is_set():
    without = create_app({**SETTINGS, "MAIL_BACKEND": None, "MAIL_SMTP_HOST": None})
    with_host = create_app({**SETTINGS, "MAIL_BACKEND": None, "MAIL_SMTP_HOST": "smtp.example.com"})

    assert (without.config["MAIL_BACKEND"], with_host.config["MAIL_BACKEND"]) == ("log", "smtp")
    assert without.extensions["mail_outbox"] == []

