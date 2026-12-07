import traceback
import uuid

import psycopg
import pytest
from fixtures.bootstrap import DUMMY_PASSWORD, connect_as, owner_login_url
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from sqlalchemy.engine import make_url

from nod.cli import build_parser, db_commands, main
from nod.config import ENV_FILE, MIGRATIONS_ENV_FILE, get_migration_settings
from nod.db import bootstrap
from nod.db.bootstrap import (
    BootstrapConflict,
    BootstrapError,
    CreatedObjects,
    bootstrap_schema,
    drop_created,
    render_env_file,
    render_migrations_env_file,
)
from nod.db.migrate import upgrade

STAGE1_TABLES = {"users", "sessions", "audit_events", "settings", "gate_items", "worker_heartbeat"}


# These tests are about the settings files themselves.
pytestmark = pytest.mark.real_settings_files


def _roles_present(admin_url: str, names: dict[str, str]) -> set[str]:
    roles = [names["owner_role"], names["app_role"]]
    with psycopg.connect(admin_url) as conn:
        present = conn.execute("SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)", (roles,))
        return {row[0] for row in present.fetchall()}


def _schema_present(admin_url: str, names: dict[str, str]) -> bool:
    with psycopg.connect(make_conninfo(admin_url, dbname=names["database"])) as conn:
        row = conn.execute("SELECT to_regnamespace('outreach') IS NOT NULL").fetchone()
        return row == (True,)


def _nothing_created(admin_url: str, names: dict[str, str]) -> bool:
    return _roles_present(admin_url, names) == set() and not _schema_present(admin_url, names)


@pytest.mark.parametrize(
    ("bad_admin_url", "expected_in_message"),
    [
        pytest.param(
            f"postgresql+psycopg://postgres:{DUMMY_PASSWORD}@127.0.0.1:5432/postgres",
            "ProgrammingError",
            id="sqlalchemy-style-url",
        ),
        pytest.param(
            f"postgresql://postgres:{DUMMY_PASSWORD}@127.0.0.1:1/postgres?connect_timeout=2",
            "failed",
            id="server-unreachable",
        ),
    ],
)
def test_connection_failures_become_a_bootstrap_error_without_the_password(
    bad_admin_url, expected_in_message
) -> None:
    with pytest.raises(BootstrapError) as excinfo:
        bootstrap_schema(
            bad_admin_url,
            database="nod_boot_unused",
            owner_role="nod_owner_unused",
            app_role="nod_app_unused",
        )
    assert not isinstance(excinfo.value, BootstrapConflict)
    assert expected_in_message in str(excinfo.value)
    # An uncaught error prints its whole chain, so the chain is part of what must stay clean.
    assert DUMMY_PASSWORD not in "".join(traceback.format_exception(excinfo.value))


def test_bootstrap_creates_the_schema_and_both_roles_in_an_existing_database(
    admin_url, names
) -> None:
    result = bootstrap_schema(admin_url, **names)
    assert _roles_present(admin_url, names) == {names["owner_role"], names["app_role"]}
    assert result.owner_password != result.app_password
    with psycopg.connect(make_conninfo(admin_url, dbname=names["database"])) as conn:
        (schema_owner,) = conn.execute(
            "SELECT nspowner::regrole::text FROM pg_namespace WHERE nspname = 'outreach'"
        ).fetchone()
    assert schema_owner == names["owner_role"]
    for role, password in (
        (result.owner_role, result.owner_password),
        (result.app_role, result.app_password),
    ):
        with connect_as(admin_url, result.database, role, password) as conn:
            assert conn.execute("SELECT 1").fetchone() == (1,)


def _schemas(admin_url: str, names: dict[str, str]) -> set[str]:
    with psycopg.connect(make_conninfo(admin_url, dbname=names["database"])) as conn:
        return {
            row[0]
            for row in conn.execute(
                "SELECT nspname FROM pg_namespace WHERE left(nspname, 3) <> 'pg_' "
                "AND nspname <> 'information_schema'"
            )
        }


def test_bootstrap_needs_no_crm_schema(admin_url, names) -> None:
    # A blank database holds only `public`: no schema and no roles of ours.
    assert _schemas(admin_url, names) == {"public"}
    result = bootstrap_schema(admin_url, **names)
    assert _roles_present(admin_url, names) == {result.owner_role, result.app_role}
    assert _schema_present(admin_url, names)
    assert _schemas(admin_url, names) == {"public", "outreach"}


def test_bootstrap_refuses_a_missing_database(admin_url) -> None:
    suffix = uuid.uuid4().hex[:8]
    missing = {
        "database": f"nod_boot_missing_{suffix}",
        "owner_role": f"nod_owner_{suffix}",
        "app_role": f"nod_app_{suffix}",
    }
    with pytest.raises(BootstrapError) as excinfo:
        bootstrap_schema(admin_url, **missing)
    assert "does not exist" in str(excinfo.value)
    assert _roles_present(admin_url, missing) == set()


def test_a_failure_after_the_schema_exists_removes_schema_and_roles(
    admin_url, names, monkeypatch
) -> None:
    def deny(*_args, **_kwargs):
        raise psycopg.errors.InsufficientPrivilege("denied")

    monkeypatch.setattr(bootstrap, "_grant_privileges", deny)
    with pytest.raises(BootstrapError) as excinfo:
        bootstrap_schema(admin_url, **names)
    assert not isinstance(excinfo.value, BootstrapConflict)
    assert "InsufficientPrivilege" in str(excinfo.value)
    assert _nothing_created(admin_url, names)


def test_a_reader_role_that_does_not_exist_undoes_the_whole_install(admin_url, names) -> None:
    with pytest.raises(BootstrapError):
        bootstrap_schema(admin_url, **names, reader_role="nod_reader_that_does_not_exist")
    assert _nothing_created(admin_url, names)


def test_cleanup_reports_what_it_could_not_remove(admin_url, names) -> None:
    result = bootstrap_schema(admin_url, **names)
    other = f"{names['database']}_other"
    with psycopg.connect(admin_url, autocommit=True) as conn:
        conn.execute(
            sql.SQL("CREATE DATABASE {} OWNER {}").format(
                sql.Identifier(other), sql.Identifier(result.owner_role)
            )
        )
    try:
        # The owner role also owns a database elsewhere, so DROP ROLE cannot succeed.
        created = CreatedObjects(roles=[result.owner_role, result.app_role], schema_created=True)
        leftovers = drop_created(admin_url, result.database, created)
        assert leftovers == [result.owner_role]
        assert not _schema_present(admin_url, names)
    finally:
        with psycopg.connect(admin_url, autocommit=True) as conn:
            conn.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(other))
            )


def test_cleanup_that_cannot_reach_the_server_reports_everything_as_left_over() -> None:
    unreachable = f"postgresql://postgres:{DUMMY_PASSWORD}@127.0.0.1:1/postgres?connect_timeout=1"
    created = CreatedObjects(roles=["nod_owner_unused", "nod_app_unused"], schema_created=True)
    assert drop_created(unreachable, "nod_boot_unused", created) == [
        "schema outreach",
        "nod_app_unused",
        "nod_owner_unused",
    ]


def test_cleanup_with_nothing_created_does_not_connect() -> None:
    unreachable = f"postgresql://postgres:{DUMMY_PASSWORD}@127.0.0.1:1/postgres?connect_timeout=1"
    assert drop_created(unreachable, "nod_boot_unused", CreatedObjects()) == []


def test_the_error_names_what_cleanup_could_not_remove() -> None:
    error = bootstrap._translate(psycopg.errors.InsufficientPrivilege("denied"), ["db1", "role1"])
    assert "Could not remove db1, role1" in str(error)


def test_running_twice_reports_a_conflict_and_keeps_the_first_install(admin_url, names) -> None:
    bootstrap_schema(admin_url, **names)
    with pytest.raises(BootstrapConflict):
        bootstrap_schema(admin_url, **names)
    # The failed second call must only undo what it created itself, never the first install.
    assert _roles_present(admin_url, names) == {names["owner_role"], names["app_role"]}
    assert _schema_present(admin_url, names)


def test_conflict_on_the_second_role_removes_only_the_first_it_created(admin_url, names) -> None:
    with psycopg.connect(admin_url, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE ROLE {}").format(sql.Identifier(names["app_role"])))
    with pytest.raises(BootstrapConflict):
        bootstrap_schema(admin_url, **names)
    # The owner role was created by this call and must be gone; the app role was not and stays.
    assert _roles_present(admin_url, names) == {names["app_role"]}
    assert not _schema_present(admin_url, names)


def test_conflict_on_the_schema_removes_the_roles_it_created_and_keeps_the_schema(
    admin_url, names
) -> None:
    with psycopg.connect(make_conninfo(admin_url, dbname=names["database"]), autocommit=True) as c:
        c.execute("CREATE SCHEMA outreach")
    with pytest.raises(BootstrapConflict):
        bootstrap_schema(admin_url, **names)
    # The roles were fresh, so they must be gone; the schema was not ours, so it must stay.
    assert _roles_present(admin_url, names) == set()
    assert _schema_present(admin_url, names)


def test_app_role_privileges_on_the_migrated_schema(admin_url, names) -> None:
    result = bootstrap_schema(admin_url, **names)
    upgrade(owner_login_url(admin_url, result), "head")
    app = result.app_role
    with psycopg.connect(make_conninfo(admin_url, dbname=result.database)) as admin:
        tables = sorted(
            row[0]
            for row in admin.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'outreach' "
                "AND tablename <> 'alembic_version'"
            )
        )
        sequences = sorted(
            row[0]
            for row in admin.execute(
                "SELECT sequencename FROM pg_sequences WHERE schemaname = 'outreach'"
            )
        )

        def can(kind: str, privilege: str, *objects: str) -> bool:
            placeholders = ", ".join(["%s::text"] * len(objects))
            query = f"SELECT has_{kind}_privilege(%s::name, {placeholders}, %s::text)"
            row = admin.execute(query, (app, *objects, privilege)).fetchone()
            return bool(row and row[0])

        assert STAGE1_TABLES <= set(tables)
        assert sequences, "the schema has identity columns, hence sequences"
        for table in tables:
            qualified = f"outreach.{table}"
            for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                assert can("table", privilege, qualified), (table, privilege)
            assert not can("table", "TRUNCATE", qualified), table
        for sequence in sequences:
            qualified = f"outreach.{sequence}"
            assert can("sequence", "USAGE", qualified), sequence
            assert can("sequence", "SELECT", qualified), sequence
            assert not can("sequence", "UPDATE", qualified), sequence
        # The schema version is the owner's: the app reads it and never writes it.
        assert can("table", "SELECT", "outreach.alembic_version")
        for privilege in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
            assert not can("table", privilege, "outreach.alembic_version"), privilege
        assert not can("schema", "CREATE", "public")
        assert not can("schema", "CREATE", "outreach")
    with connect_as(admin_url, result.database, app, result.app_password) as conn:
        for table in tables:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(
                    sql.SQL("ALTER TABLE outreach.{} ADD COLUMN probe int").format(
                        sql.Identifier(table)
                    )
                )
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(sql.SQL("DROP TABLE outreach.{}").format(sql.Identifier(table)))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("CREATE TABLE outreach.intruder (x int)")


def test_the_owner_migrates_into_outreach_through_its_search_path(admin_url, names) -> None:
    result = bootstrap_schema(admin_url, **names)
    upgrade(owner_login_url(admin_url, result), "head")
    with psycopg.connect(make_conninfo(admin_url, dbname=result.database)) as conn:
        rows = conn.execute("SELECT schemaname, tablename FROM pg_tables").fetchall()
    in_outreach = {table for schema, table in rows if schema == "outreach"}
    in_public = {table for schema, table in rows if schema == "public"}
    assert STAGE1_TABLES <= in_outreach
    assert STAGE1_TABLES.isdisjoint(in_public)


def test_the_reader_role_can_only_read_outreach(admin_url, names) -> None:
    reader = f"nod_reader_{names['owner_role'].removeprefix('nod_owner_')}"
    with psycopg.connect(admin_url, autocommit=True) as conn:
        conn.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(reader), sql.Literal(DUMMY_PASSWORD)
            )
        )
    try:
        result = bootstrap_schema(admin_url, **names, reader_role=reader)
        upgrade(owner_login_url(admin_url, result), "head")
        with connect_as(admin_url, result.database, reader, DUMMY_PASSWORD) as conn:
            assert conn.execute("SELECT count(*) FROM outreach.settings").fetchone() == (1,)
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute("UPDATE outreach.settings SET global_pause = true")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute("CREATE TABLE outreach.intruder (x int)")
    finally:
        with psycopg.connect(
            make_conninfo(admin_url, dbname=names["database"]), autocommit=True
        ) as c:
            c.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(reader)))
        with psycopg.connect(admin_url, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(reader)))


def _url_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if "_URL=" in line and not line.startswith("#")]


def test_env_files_split_the_credentials_and_never_hold_the_admin_password(
    admin_url, names
) -> None:
    result = bootstrap_schema(admin_url, **names)
    app_text = render_env_file(result, host="127.0.0.1", port=5432)
    mig_text = render_migrations_env_file(result, host="127.0.0.1", port=5432)
    location = f"@127.0.0.1:5432/{result.database}"
    expected_app = f"NOD_DATABASE_URL=postgresql+psycopg://{result.app_role}:{result.app_password}"
    expected_owner = (
        f"NOD_MIGRATIONS_DATABASE_URL=postgresql+psycopg://{result.owner_role}:"
        f"{result.owner_password}"
    )
    assert expected_app + location in app_text
    assert expected_owner + location in mig_text
    assert result.app_password != result.owner_password
    # The split is the point: nothing the services read may carry the owner credential, and the
    # file only Administrators read has no use for the app one.
    assert "NOD_MIGRATIONS_DATABASE_URL" not in app_text
    assert result.owner_password not in app_text
    assert "NOD_DATABASE_URL" not in mig_text
    assert result.app_password not in mig_text
    # Credentials can only sit in a URL's userinfo, so compare those parts. A substring search of
    # the whole text proves nothing for a weak admin password: CI's "postgres" is inside the
    # "postgresql" scheme of every URL.
    admin = conninfo_to_dict(admin_url)
    for text in (app_text, mig_text):
        (line,) = _url_lines(text)
        url = make_url(line.partition("=")[2])
        assert url.username != admin["user"]
        assert url.password != admin["password"]


def test_the_app_env_file_carries_the_bind_and_cookie_settings(admin_url, names) -> None:
    result = bootstrap_schema(admin_url, **names)
    lines = render_env_file(result, host="127.0.0.1", port=5432).splitlines()
    assert lines[0].startswith("#")
    assert {"NOD_BIND_HOST=127.0.0.1", "NOD_BIND_PORT=8400", "NOD_COOKIE_SECURE=true"} <= set(lines)


def test_the_migrations_env_file_is_a_commented_header_and_one_url(admin_url, names) -> None:
    result = bootstrap_schema(admin_url, **names)
    lines = render_migrations_env_file(result, host="127.0.0.1", port=5432).splitlines()
    header = lines[0].lower()
    assert header.startswith("#")
    for phrase in ("bootstrap-db", "owner", "administrators", "never commit or share"):
        assert phrase in header
    body = [line for line in lines if line and not line.startswith("#")]
    assert len(body) == 1
    assert body[0].startswith("NOD_MIGRATIONS_DATABASE_URL=postgresql+psycopg://")


def _bootstrap_args(env_out, migrations_out, names) -> list[str]:
    return [
        "bootstrap-db",
        "--admin-url-env",
        "NOD_BOOT_ADMIN",
        "--env-out",
        str(env_out),
        "--migrations-env-out",
        str(migrations_out),
        "--database",
        names["database"],
        "--owner-role",
        names["owner_role"],
        "--app-role",
        names["app_role"],
    ]


def _out_paths(tmp_path):
    return tmp_path / "etc" / "nod.env", tmp_path / "etc" / "migrations.env"


def test_cli_defaults_the_migrations_file_next_to_the_app_file() -> None:
    args = build_parser().parse_args(["bootstrap-db"])
    assert args.env_out == ENV_FILE
    assert args.migrations_env_out == MIGRATIONS_ENV_FILE


def test_cli_bootstrap_db_defaults() -> None:
    args = build_parser().parse_args(["bootstrap-db"])
    assert args.database == "nod"
    assert args.owner_role == "outreach_owner"
    assert args.app_role == "outreach_app"
    assert args.reader_role is None


def test_cli_writes_both_files_when_absent(tmp_path, monkeypatch, capsys, admin_url, names) -> None:
    monkeypatch.setenv("NOD_BOOT_ADMIN", admin_url)
    env_out, migrations_out = _out_paths(tmp_path)
    assert main(_bootstrap_args(env_out, migrations_out, names)) == 0
    app_text = env_out.read_text(encoding="utf-8")
    mig_text = migrations_out.read_text(encoding="utf-8")
    (app_line,) = _url_lines(app_text)
    (owner_line,) = _url_lines(mig_text)
    assert app_line.startswith("NOD_DATABASE_URL=")
    assert owner_line.startswith("NOD_MIGRATIONS_DATABASE_URL=")
    app_url = make_url(app_line.partition("=")[2])
    owner_url = make_url(owner_line.partition("=")[2])
    assert (app_url.username, owner_url.username) == (names["app_role"], names["owner_role"])
    # The owner credential is in the migrations file only, the app one in the app file only.
    assert owner_url.password not in app_text
    assert app_url.password not in mig_text
    assert "NOD_MIGRATIONS_DATABASE_URL" not in app_text
    out = capsys.readouterr().out
    assert str(env_out) in out
    assert str(migrations_out) in out
    # The password of neither login is ever printed.
    assert app_url.password not in out
    assert owner_url.password not in out


def test_cli_refuses_to_overwrite_existing_env(tmp_path, monkeypatch, admin_url, names) -> None:
    monkeypatch.setenv("NOD_BOOT_ADMIN", admin_url)
    env_out, migrations_out = _out_paths(tmp_path)
    env_out.parent.mkdir()
    env_out.write_text("existing", encoding="utf-8")
    assert main(_bootstrap_args(env_out, migrations_out, names)) == 1
    assert env_out.read_text(encoding="utf-8") == "existing"
    assert not migrations_out.exists()
    assert _nothing_created(admin_url, names)


def test_cli_refuses_when_the_migrations_file_exists_and_leaves_no_new_file(
    tmp_path, monkeypatch, admin_url, names
) -> None:
    monkeypatch.setenv("NOD_BOOT_ADMIN", admin_url)
    env_out, migrations_out = _out_paths(tmp_path)
    migrations_out.parent.mkdir()
    migrations_out.write_text("existing", encoding="utf-8")
    assert main(_bootstrap_args(env_out, migrations_out, names)) == 1
    assert migrations_out.read_text(encoding="utf-8") == "existing"
    assert not env_out.exists()
    assert _nothing_created(admin_url, names)


def test_cli_creates_nothing_when_the_env_file_cannot_be_created(
    tmp_path, monkeypatch, admin_url, names
) -> None:
    monkeypatch.setenv("NOD_BOOT_ADMIN", admin_url)
    blocker = tmp_path / "etc"
    blocker.write_text("a file where the directory should be", encoding="utf-8")
    assert main(_bootstrap_args(blocker / "nod.env", tmp_path / "migrations.env", names)) == 1
    assert not (tmp_path / "migrations.env").exists()
    assert _nothing_created(admin_url, names)


def test_cli_removes_the_app_file_when_the_migrations_file_cannot_be_created(
    tmp_path, monkeypatch, admin_url, names
) -> None:
    monkeypatch.setenv("NOD_BOOT_ADMIN", admin_url)
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where the directory should be", encoding="utf-8")
    env_out = tmp_path / "etc" / "nod.env"
    assert main(_bootstrap_args(env_out, blocker / "migrations.env", names)) == 1
    assert not env_out.exists()
    assert _nothing_created(admin_url, names)


def test_cli_removes_both_files_when_bootstrap_fails(
    tmp_path, monkeypatch, admin_url, names
) -> None:
    monkeypatch.setenv("NOD_BOOT_ADMIN", admin_url)

    def deny(*_args, **_kwargs):
        raise psycopg.errors.InsufficientPrivilege("denied")

    # Bootstrap fails after both files were created.
    monkeypatch.setattr(bootstrap, "_grant_privileges", deny)
    env_out, migrations_out = _out_paths(tmp_path)
    assert main(_bootstrap_args(env_out, migrations_out, names)) == 1
    assert not env_out.exists()
    assert not migrations_out.exists()


def test_cli_removes_both_files_when_writing_the_second_one_fails(
    tmp_path, monkeypatch, admin_url, names
) -> None:
    monkeypatch.setenv("NOD_BOOT_ADMIN", admin_url)

    def explode(*_args, **_kwargs):
        raise RuntimeError("render failed")

    # By now the first file is already written: neither may be left behind half-finished.
    monkeypatch.setattr(bootstrap, "render_migrations_env_file", explode)
    env_out, migrations_out = _out_paths(tmp_path)
    with pytest.raises(RuntimeError, match="render failed"):
        main(_bootstrap_args(env_out, migrations_out, names))
    assert not env_out.exists()
    assert not migrations_out.exists()


@pytest.mark.parametrize(
    "bad_admin_url",
    [
        pytest.param(
            f"postgresql+psycopg://postgres:{DUMMY_PASSWORD}@127.0.0.1:5432/postgres",
            id="sqlalchemy-style-url",
        ),
        pytest.param(
            f"postgresql://postgres:{DUMMY_PASSWORD}@127.0.0.1:1/postgres?connect_timeout=2",
            id="server-unreachable",
        ),
    ],
)
def test_cli_error_never_prints_the_admin_password(
    tmp_path, monkeypatch, capsys, bad_admin_url
) -> None:
    monkeypatch.setenv("NOD_BOOT_ADMIN", bad_admin_url)
    env_out, migrations_out = _out_paths(tmp_path)
    unused = {
        "database": "nod_boot_unused",
        "owner_role": "nod_owner_unused",
        "app_role": "nod_app_unused",
    }
    assert main(_bootstrap_args(env_out, migrations_out, unused)) == 1
    captured = capsys.readouterr()
    assert DUMMY_PASSWORD not in captured.out + captured.err
    assert captured.err.startswith("error:")
    assert not env_out.exists()
    assert not migrations_out.exists()


def test_migrate_command_is_idempotent(cli_env) -> None:
    assert main(["migrate"]) == 0


def test_migrate_reads_the_owner_url_through_the_migration_settings(tmp_path, monkeypatch) -> None:
    owner = "postgresql+psycopg://owner:secret@127.0.0.1:5432/db"
    app_file = tmp_path / "app.env"
    app_file.write_text("NOD_DATABASE_URL=postgresql+psycopg://app:p@127.0.0.1:5432/db\n")
    mig_file = tmp_path / "migrations.env"
    mig_file.write_text(f"NOD_MIGRATIONS_DATABASE_URL={owner}\n")
    monkeypatch.delenv("NOD_DATABASE_URL", raising=False)
    monkeypatch.delenv("NOD_MIGRATIONS_DATABASE_URL", raising=False)
    monkeypatch.setattr(
        db_commands, "get_migration_settings", lambda: get_migration_settings((app_file, mig_file))
    )
    upgraded: list[str] = []
    monkeypatch.setattr(db_commands.migrate, "upgrade", upgraded.append)
    assert main(["migrate"]) == 0
    assert upgraded == [owner]


def test_migrate_without_the_owner_file_names_it(tmp_path, monkeypatch, capsys) -> None:
    # Post-split layout: etc/nod.env holds only the app login and etc/migrations.env is gone.
    app_file = tmp_path / "app.env"
    app_file.write_text("NOD_DATABASE_URL=postgresql+psycopg://app:p@127.0.0.1:5432/db\n")
    missing = tmp_path / "migrations.env"
    monkeypatch.delenv("NOD_DATABASE_URL", raising=False)
    monkeypatch.delenv("NOD_MIGRATIONS_DATABASE_URL", raising=False)
    monkeypatch.setattr(db_commands, "ENV_FILE", app_file)
    monkeypatch.setattr(db_commands, "MIGRATIONS_ENV_FILE", missing)
    monkeypatch.setattr(
        db_commands, "get_migration_settings", lambda: get_migration_settings((app_file, missing))
    )
    upgraded: list[str] = []
    monkeypatch.setattr(db_commands.migrate, "upgrade", upgraded.append)
    assert main(["migrate"]) == 1
    assert capsys.readouterr().err.strip() == (
        "error: etc/migrations.env is missing; the database owner login lives there"
    )
    assert upgraded == []


def test_migrate_with_a_settings_file_that_holds_no_login_uses_the_environment(
    tmp_path, monkeypatch
) -> None:
    # A copy of the template: operator settings only, the database login in the environment.
    url = "postgresql+psycopg://dev:p@127.0.0.1:5432/db"
    app_file, mig_file = tmp_path / "app.env", tmp_path / "absent-migrations.env"
    app_file.write_text("NOD_COOKIE_SECURE=false\n# NOD_DATABASE_URL=postgresql+psycopg://x\n")
    monkeypatch.setenv("NOD_DATABASE_URL", url)
    monkeypatch.delenv("NOD_MIGRATIONS_DATABASE_URL", raising=False)
    monkeypatch.setattr(db_commands, "ENV_FILE", app_file)
    monkeypatch.setattr(db_commands, "MIGRATIONS_ENV_FILE", mig_file)
    monkeypatch.setattr(
        db_commands, "get_migration_settings", lambda: get_migration_settings((app_file, mig_file))
    )
    upgraded: list[str] = []
    monkeypatch.setattr(db_commands.migrate, "upgrade", upgraded.append)
    assert main(["migrate"]) == 0
    assert upgraded == [url]


def test_migrate_with_no_env_files_still_uses_the_environment(tmp_path, monkeypatch) -> None:
    # CI and the e2e workflow pass NOD_DATABASE_URL in the environment and have no etc files.
    url = "postgresql+psycopg://ci:p@127.0.0.1:5432/db"
    app_file, mig_file = tmp_path / "absent-app.env", tmp_path / "absent-migrations.env"
    monkeypatch.setenv("NOD_DATABASE_URL", url)
    monkeypatch.delenv("NOD_MIGRATIONS_DATABASE_URL", raising=False)
    monkeypatch.setattr(db_commands, "ENV_FILE", app_file)
    monkeypatch.setattr(db_commands, "MIGRATIONS_ENV_FILE", mig_file)
    monkeypatch.setattr(
        db_commands, "get_migration_settings", lambda: get_migration_settings((app_file, mig_file))
    )
    upgraded: list[str] = []
    monkeypatch.setattr(db_commands.migrate, "upgrade", upgraded.append)
    assert main(["migrate"]) == 0
    assert upgraded == [url]
