from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import MetaData

RETAILER_SCHEMA = "retailer"

# Every model in this service lives in the retailer schema.
db = SQLAlchemy(metadata=MetaData(schema=RETAILER_SCHEMA))


def _include_name(name, type_, parent_names):
    # Autogenerate compares only this service's schema; supplier tables are migrated by the supplier service.
    if type_ == "schema":
        return name == RETAILER_SCHEMA
    return True


# Keeps alembic_version in the retailer schema so it never collides with the supplier service's migrations.
migrate = Migrate(
    render_as_batch=False,
    include_schemas=True,
    include_name=_include_name,
    version_table_schema=RETAILER_SCHEMA,
)
