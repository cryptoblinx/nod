"""Create the outreach schema and its roles inside an existing PostgreSQL database.

Nothing here creates or drops a database, and nothing revokes anything from PUBLIC. The owner role
owns the `outreach` schema and migrates it; the app role gets data rights on it, and nothing
outside it.
"""

import secrets
from dataclasses import dataclass, field

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from nod.constants import OUTREACH_SCHEMA

PASSWORD_BYTES = 32


class BootstrapError(Exception):
    """Bootstrap failed.

    The message is fixed text plus the psycopg error class and SQLSTATE, never str(exc): psycopg
    echoes the whole connection string, password included, in some of its messages.
    """


class BootstrapConflict(BootstrapError):
    """The schema or one of the roles already exists."""


@dataclass(frozen=True)
class BootstrapResult:
    database: str
    owner_role: str
    app_role: str
    owner_password: str
    app_password: str


@dataclass
class CreatedObjects:
    """What one bootstrap call has created so far, so a failure can undo exactly that."""

    roles: list[str] = field(default_factory=list)
    schema_created: bool = False


def bootstrap_schema(
    admin_url: str,
    *,
    database: str,
    owner_role: str = "outreach_owner",
    app_role: str = "outreach_app",
    reader_role: str | None = None,
) -> BootstrapResult:
    result = BootstrapResult(
        database=database,
        owner_role=owner_role,
        app_role=app_role,
        owner_password=secrets.token_urlsafe(PASSWORD_BYTES),
        app_password=secrets.token_urlsafe(PASSWORD_BYTES),
    )
    created = CreatedObjects()
    try:
        _require_database(admin_url, database)
        _create_objects(admin_url, result, created)
        _grant_privileges(admin_url, result, reader_role)
    except psycopg.Error as exc:
        leftovers = drop_created(admin_url, database, created)
        # "from None": an uncaught error would otherwise print the chained psycopg error.
        raise _translate(exc, leftovers) from None
    return result


def _require_database(admin_url: str, database: str) -> None:
    with psycopg.connect(admin_url, autocommit=True) as conn:
        found = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (database,)).fetchone()
    if found is None:
        raise BootstrapError(f"database {database!r} does not exist; create it first")


def _create_objects(admin_url: str, result: BootstrapResult, created: CreatedObjects) -> None:
    logins = ((result.owner_role, result.owner_password), (result.app_role, result.app_password))
    with psycopg.connect(make_conninfo(admin_url, dbname=result.database), autocommit=True) as conn:
        for role, password in logins:
            conn.execute(
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(password)
                )
            )
            created.roles.append(role)
        conn.execute(
            sql.SQL("CREATE SCHEMA {} AUTHORIZATION {}").format(
                sql.Identifier(OUTREACH_SCHEMA), sql.Identifier(result.owner_role)
            )
        )
        created.schema_created = True


def _grant_privileges(admin_url: str, result: BootstrapResult, reader_role: str | None) -> None:
    owner, app, db, outreach = (
        sql.Identifier(n)
        for n in (result.owner_role, result.app_role, result.database, OUTREACH_SCHEMA)
    )
    statements = [
        # CONNECT only: PUBLIC keeps whatever it already has on the database.
        sql.SQL("GRANT CONNECT ON DATABASE {} TO {}, {}").format(db, owner, app),
        sql.SQL("ALTER ROLE {} IN DATABASE {} SET search_path = {}").format(owner, db, outreach),
        sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(outreach, app),
        sql.SQL(
            "ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA {} "
            "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {}"
        ).format(owner, outreach, app),
        sql.SQL(
            "ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA {} "
            "GRANT USAGE, SELECT ON SEQUENCES TO {}"
        ).format(owner, outreach, app),
    ]
    if reader_role is not None:
        reader = sql.Identifier(reader_role)
        statements += [
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(db, reader),
            sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(outreach, reader),
            sql.SQL(
                "ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA {} GRANT SELECT ON TABLES TO {}"
            ).format(owner, outreach, reader),
        ]
    with psycopg.connect(make_conninfo(admin_url, dbname=result.database), autocommit=True) as conn:
        for statement in statements:
            conn.execute(statement)


def drop_created(admin_url: str, database: str, created: CreatedObjects) -> list[str]:
    """Undo a failed bootstrap, best effort; return what could not be removed.

    Only what this call created is touched, so an earlier install that caused the conflict stays.
    The schema goes first because the owner role owns it; DROP OWNED also takes back every grant
    and default privilege the role was given.
    """
    if not created.schema_created and not created.roles:
        return []
    schema_label = f"schema {OUTREACH_SCHEMA}"
    leftovers: list[str] = []
    try:
        with psycopg.connect(make_conninfo(admin_url, dbname=database), autocommit=True) as conn:
            if created.schema_created:
                try:
                    conn.execute(
                        sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(OUTREACH_SCHEMA))
                    )
                except psycopg.Error:
                    leftovers.append(schema_label)
            for role in reversed(created.roles):
                try:
                    conn.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
                    conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
                except psycopg.Error:
                    leftovers.append(role)
    except psycopg.Error:
        everything = [schema_label] if created.schema_created else []
        return everything + list(reversed(created.roles))
    return leftovers


def _translate(exc: psycopg.Error, leftovers: list[str]) -> BootstrapError:
    """Turn a psycopg error into a BootstrapError whose message cannot contain the admin URL."""
    error_type: type[BootstrapError]
    if isinstance(exc, psycopg.errors.DuplicateObject | psycopg.errors.DuplicateSchema):
        # Server-side text such as: role "x" already exists. It never includes connection info.
        error_type = BootstrapConflict
        message = f"role or schema already exists: {exc.diag.message_primary or 'name taken'}"
    else:
        error_type = BootstrapError
        state = f", SQLSTATE {exc.sqlstate}" if exc.sqlstate else ""
        message = (
            f"database bootstrap failed ({type(exc).__name__}{state}); check the admin URL, "
            "that the server is running, and that the admin role is a superuser"
        )
    if leftovers:
        message += f". Could not remove {', '.join(leftovers)}; drop them by hand before retrying"
    return error_type(message)


def render_env_file(result: BootstrapResult, *, host: str, port: int) -> str:
    """The file the API and the worker read: the app role only, never the owner credential."""
    location = f"{host}:{port}/{result.database}"
    return "\n".join(
        [
            "# Generated by `nod bootstrap-db`. Never commit or share this file.",
            f"NOD_DATABASE_URL=postgresql+psycopg://{result.app_role}:{result.app_password}"
            f"@{location}",
            "NOD_BIND_HOST=127.0.0.1",
            "NOD_BIND_PORT=8400",
            "NOD_COOKIE_SECURE=true",
            "",
        ]
    )


def render_migrations_env_file(result: BootstrapResult, *, host: str, port: int) -> str:
    """The file only `migrate` reads: the owner role, which can change the schema."""
    location = f"{host}:{port}/{result.database}"
    return "\n".join(
        [
            "# Generated by `nod bootstrap-db`. Database OWNER credentials, read only by "
            "`migrate`. Administrators only. Never commit or share this file.",
            f"NOD_MIGRATIONS_DATABASE_URL=postgresql+psycopg://{result.owner_role}:"
            f"{result.owner_password}@{location}",
            "",
        ]
    )
