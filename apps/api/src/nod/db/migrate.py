"""Run Alembic programmatically against an explicit database URL."""

from pathlib import Path

from alembic import command
from alembic.config import Config

from nod.constants import OUTREACH_SCHEMA

API_ROOT = Path(__file__).resolve().parents[3]


def include_name(name: str | None, type_: str, parent_names: dict) -> bool:
    """Alembic's autogenerate filter: compare the outreach schema only.

    The database may be shared, so `public` and any other schema hold tables nod neither
    owns nor may touch.
    """
    if type_ == "schema":
        return name == OUTREACH_SCHEMA
    # Alembic's own table, which a bare MigrationContext (the model check in the tests) does not
    # know to skip because its version_table_schema is not set.
    return not (type_ == "table" and name == "alembic_version")


def _config(url: str) -> Config:
    config = Config(str(API_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(API_ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return config


def upgrade(url: str, revision: str = "head") -> None:
    command.upgrade(_config(url), revision)


def downgrade(url: str, revision: str) -> None:
    command.downgrade(_config(url), revision)
