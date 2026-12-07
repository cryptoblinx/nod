from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

from nod.constants import OUTREACH_SCHEMA

NAMING_CONVENTION = {
    # Not column_0_label: with a schema it becomes outreach_<table>_<column>, which would rename
    # every index.
    "ix": "ix_%(table_name)s_%(column_0_name)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    # nod lives in its own schema, so it can share a database; nothing here is in public.
    metadata = MetaData(schema=OUTREACH_SCHEMA, naming_convention=NAMING_CONVENTION)
