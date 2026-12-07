"""Throwaway databases and roles for the bootstrap tests."""

import uuid
from collections.abc import Iterator

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo
from sqlalchemy.engine import make_url

from fixtures.database import MaskedUrl
from nod.db.bootstrap import BootstrapResult

DUMMY_PASSWORD = "DUMMYPW123"  # A marker that must never appear in any output.


def url_for(
    admin_url: str,
    database: str,
    *,
    user: str | None = None,
    password: str | None = None,
    driver: str | None = None,
) -> MaskedUrl:
    url = make_url(admin_url).set(database=database)
    if user is not None:
        url = url.set(username=user, password=password)
    if driver is not None:
        url = url.set(drivername=driver)
    return MaskedUrl(url.render_as_string(hide_password=False))


def owner_login_url(admin_url: str, result: BootstrapResult) -> MaskedUrl:
    return url_for(
        admin_url,
        result.database,
        user=result.owner_role,
        password=result.owner_password,
        driver="postgresql+psycopg",
    )


def made_names(admin_url: str) -> Iterator[dict[str, str]]:
    """A throwaway database nod_boot_<suffix> with nothing in it, and its role names."""
    suffix = uuid.uuid4().hex[:8]
    created = {
        "database": f"nod_boot_{suffix}",
        "owner_role": f"nod_owner_{suffix}",
        "app_role": f"nod_app_{suffix}",
    }
    try:
        with psycopg.connect(admin_url, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(created["database"])))
        yield created
    finally:
        with psycopg.connect(admin_url, autocommit=True) as conn:
            conn.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                    sql.Identifier(created["database"])
                )
            )
            for role in (created["owner_role"], created["app_role"]):
                conn.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))


@pytest.fixture
def names(admin_url: str) -> Iterator[dict[str, str]]:
    yield from made_names(admin_url)


def connect_as(admin_url: str, database: str, user: str, password: str) -> psycopg.Connection:
    info = make_conninfo(admin_url, dbname=database, user=user, password=password)
    return psycopg.connect(info, autocommit=True)
