from alembic import context
from sqlalchemy import Connection, create_engine, pool, text

import nod.db.models  # noqa: F401  (registers tables)
from nod.config import get_migration_settings
from nod.db.base import Base
from nod.db.migrate import OUTREACH_SCHEMA, include_name

config = context.config


def _url() -> str:
    return (
        config.get_main_option("sqlalchemy.url")
        or get_migration_settings().effective_migrations_url
    )


def _prepare_schema(connection: Connection) -> None:
    """Create the outreach schema when missing.

    Creating the schema only works for a superuser (tests, CI, development). In an installed
    database `bootstrap-db` created it and gave it to the owner, so this finds it and does nothing.
    A `public.alembic_version` belongs to another application of a shared database and is never
    touched: this application's version table lives in the outreach schema.
    """
    with connection.begin():
        has_schema = connection.scalar(
            text(f"SELECT to_regnamespace('{OUTREACH_SCHEMA}') IS NOT NULL")
        )
        if not has_schema:
            connection.execute(text(f"CREATE SCHEMA {OUTREACH_SCHEMA}"))


def run_migrations_online() -> None:
    engine = create_engine(_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        _prepare_schema(connection)
        context.configure(
            connection=connection,
            target_metadata=Base.metadata,
            compare_type=True,
            version_table_schema=OUTREACH_SCHEMA,
            include_schemas=True,
            include_name=include_name,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    raise RuntimeError("Offline migrations are not supported; run against a database.")
run_migrations_online()
