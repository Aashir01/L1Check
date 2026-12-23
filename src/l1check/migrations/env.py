from alembic import context

from l1check.config import get_settings
from l1check.db import Base, UTCDateTime, make_engine

config = context.config


def render_item(type_, obj, autogen_context):
    """Migrations must not import app code, which may change after they are written."""
    if type_ == "type" and isinstance(obj, UTCDateTime):
        return "sa.DateTime(timezone=True)"
    return False


def run(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        render_as_batch=connection.dialect.name == "sqlite",
        render_item=render_item,
    )
    with context.begin_transaction():
        context.run_migrations()


connection = config.attributes.get("connection")
if connection is not None:
    run(connection)
else:
    with make_engine(get_settings().database_url).begin() as conn:
        run(conn)
