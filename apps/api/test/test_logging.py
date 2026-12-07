import json
import logging
import time

import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, StatementError

from nod import logging_setup
from nod.logging_setup import REDACTED, redact, setup_logging


def test_redacts_password_in_connection_url() -> None:
    raw = "postgresql+psycopg://nod_app:s3cr3t-Value@127.0.0.1:5432/db"
    assert redact(raw) == f"postgresql+psycopg://nod_app:{REDACTED}@127.0.0.1:5432/db"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("password=hunter2&next=1", f"password={REDACTED}&next=1"),
        ('{"token": "abc.def"}', f'{{"token": "{REDACTED}"}}'),
        ("refresh_token: 1//0gAbC", f"refresh_token: {REDACTED}"),
        ("csrf_token=xyz", f"csrf_token={REDACTED}"),
        ("Authorization: Bearer eyJhbGciOi.x.y", f"Authorization: Bearer {REDACTED}"),
        ("db_password=hunter2", f"db_password={REDACTED}"),
        ("client_secret: abc123", f"client_secret: {REDACTED}"),
        ("x-api-key=abc123", f"x-api-key={REDACTED}"),
        ("accessToken=abc.def", f"accessToken={REDACTED}"),
        ('{"user_password": "pw1"}', f'{{"user_password": "{REDACTED}"}}'),
        ("redis://:pw@h:6379/0", f"redis://:{REDACTED}@h:6379/0"),
    ],
)
def test_redacts_secret_shapes(raw: str, expected: str) -> None:
    assert redact(raw) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Synced 12 messages for mailbox 3",
        "Password changed for admin",
        "token bucket refilled",
        "Worker heartbeat ok",
        "max_tokens=500",
        "tokens used: 1200",
        "password_policy updated",
        "secretary=Ana",
        "http://host:8080/x",
    ],
)
def test_leaves_ordinary_messages_alone(text: str) -> None:
    assert redact(text) == text


@pytest.mark.parametrize(
    "line",
    [
        pytest.param("-".join(["a"] * 100_000), id="hyphen-words-200kb"),
        pytest.param("a://a:" * 33_333, id="unclosed-user-candidates-200kb"),
        pytest.param("a://:" * 40_000, id="empty-user-candidates-200kb"),
    ],
)
def test_redaction_is_fast_on_long_lines(line: str) -> None:
    start = time.perf_counter()
    result = redact(line)
    elapsed = time.perf_counter() - start
    assert elapsed < 1.0, f"redact took {elapsed:.2f}s on {len(line)} chars"
    assert result == line


def _flush() -> None:
    for handler in logging.getLogger().handlers:
        handler.flush()


def test_child_logger_message_is_redacted_in_file(tmp_path, clean_root_logger) -> None:
    path = setup_logging(tmp_path, "api")
    logging.getLogger("nod.some.child").warning("login with password=%s", "hunter2")
    _flush()
    content = path.read_text(encoding="utf-8")
    entry = json.loads(content.strip().splitlines()[-1])
    assert entry["msg"] == f"login with password={REDACTED}"
    assert entry["logger"] == "nod.some.child"
    assert entry["level"] == "WARNING"
    assert "hunter2" not in content


def test_exception_text_is_redacted(tmp_path, clean_root_logger) -> None:
    path = setup_logging(tmp_path, "worker")
    try:
        raise RuntimeError("connect failed for postgresql://u:topsecret@db/x")
    except RuntimeError:
        logging.getLogger("nod.worker").exception("boom")
    _flush()
    content = path.read_text(encoding="utf-8")
    assert "topsecret" not in content
    assert "RuntimeError" in content


def test_setup_is_idempotent(tmp_path, clean_root_logger) -> None:
    setup_logging(tmp_path, "api")
    setup_logging(tmp_path, "api")
    ours = [h for h in logging.getLogger().handlers if getattr(h, "_nod", False)]
    assert len(ours) == 2  # one file handler + one stderr handler


def test_http_libraries_do_not_log_request_urls_once_logging_is_set_up(
    tmp_path, clean_root_logger
) -> None:
    names = ("httpx", "httpcore")
    before = {name: logging.getLogger(name).level for name in names}
    try:
        for name in names:
            logging.getLogger(name).setLevel(logging.NOTSET)  # as a fresh process has it
        path = setup_logging(tmp_path, "api")
        for name in names:
            logging.getLogger(name).info("HTTP Request: GET https://x.example.com/ana@brandco.com")
            logging.getLogger(name).warning("a warning still gets through")
        _flush()
    finally:
        for name, level in before.items():
            logging.getLogger(name).setLevel(level)
    content = path.read_text(encoding="utf-8")
    assert "ana@brandco.com" not in content
    assert content.count("a warning still gets through") == len(names)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            'duplicate key value violates unique constraint "uq_leads_email"\n'
            "DETAIL:  Key (email)=(ana@brandco.com) already exists.",
            f'duplicate key value violates unique constraint "uq_leads_email"\nDETAIL: {REDACTED}',
        ),
        (
            "unsupported Unicode escape sequence\n"
            'CONTEXT:  JSON data, line 1: {"email": "ana@brandco.com", "name": "Ana',
            f"unsupported Unicode escape sequence\nCONTEXT: {REDACTED}",
        ),
        pytest.param(
            # repr(exc) and a flattened str(exc) turn the newlines into the two characters \n.
            r"""IntegrityError('(psycopg.errors.UniqueViolation) duplicate key value violates """
            r"""unique constraint "uq_leads_email"\nDETAIL:  Key (email)=(ana@brandco.com) """
            r"""already exists.\n[SQL: SELECT 1]')""",
            r"""IntegrityError('(psycopg.errors.UniqueViolation) duplicate key value violates """
            r"""unique constraint "uq_leads_email"\nDETAIL: """
            + REDACTED
            + r"""\n[SQL: SELECT 1]')""",
            id="detail-in-a-repr",
        ),
        pytest.param(
            r"""DataError('(psycopg.errors.InvalidJsonText) bad json\nCONTEXT:  JSON data, """
            r"""line 1: {"email": "ana@brandco.com"}\n[SQL: SELECT 1]')""",
            r"""DataError('(psycopg.errors.InvalidJsonText) bad json\nCONTEXT: """
            + REDACTED
            + r"""\n[SQL: SELECT 1]')""",
            id="context-in-a-repr",
        ),
        pytest.param(
            "insert failed: DETAIL:  Key (email)=(ana@brandco.com) already exists.",
            f"insert failed: DETAIL: {REDACTED}",
            id="detail-in-the-middle-of-a-line",
        ),
    ],
)
def test_postgres_detail_and_context_lines_are_dropped(raw: str, expected: str) -> None:
    # PostgreSQL echoes row values in these two lines of an error message, wherever they land.
    assert redact(raw) == expected


def test_the_access_log_keeps_the_path_but_never_the_query(tmp_path, clean_root_logger) -> None:
    path = setup_logging(tmp_path, "api")
    access = logging.getLogger("uvicorn.access")
    targets = (
        "/api/leads?search=ana@brandco.com",
        "/api/leads?q=ana%40brandco.com&limit=50",
        '/api/leads?q=ana"brandco.com&x=1',  # a raw quote must not end the query early
    )
    for target in targets:
        # The call uvicorn makes for every request (uvicorn/protocols/http/h11_impl.py).
        access.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:50000", "GET", target, "1.1", 200)
    _flush()
    content = path.read_text(encoding="utf-8")
    messages = [json.loads(line)["msg"] for line in content.strip().splitlines()]
    assert messages == ['127.0.0.1:50000 - "GET /api/leads HTTP/1.1" 200'] * len(targets)
    assert "brandco" not in content


def test_an_access_line_of_an_unexpected_shape_loses_everything_after_the_question_mark(
    tmp_path, clean_root_logger
) -> None:
    # If uvicorn ever changes the arguments of its access line, drop too much rather than leak.
    path = setup_logging(tmp_path, "api")
    logging.getLogger("uvicorn.access").info("GET %s done", "/api/leads?q=ana@brandco.com")
    _flush()
    content = path.read_text(encoding="utf-8")
    assert json.loads(content.strip())["msg"] == "GET /api/leads"
    assert "brandco" not in content


def test_a_failed_statement_message_has_no_parameter_values(engine) -> None:
    probe = "ana" + "@brandco.com"
    with pytest.raises(DBAPIError) as failure, engine.connect() as conn:
        conn.execute(text("SELECT CAST(:probe AS text), 1 / 0"), {"probe": probe})
    message = str(failure.value)
    assert "division by zero" in message  # the error itself is still reported
    assert "SQL parameters hidden" in message
    assert probe not in message


def _invalid_integer(conn, probe: str) -> None:
    conn.execute(text("SELECT CAST(:probe AS integer)"), {"probe": probe})


def _unique_violation(conn, probe: str) -> None:
    conn.execute(text("CREATE TEMP TABLE probe_leads (email text PRIMARY KEY)"))
    insert = text("INSERT INTO probe_leads (email) VALUES (:probe)")
    conn.execute(insert, {"probe": probe})
    conn.execute(insert, {"probe": probe})


# Each way a handler might put a caught database error into a log line.
def _log_with_traceback(log: logging.Logger, exc: Exception) -> None:
    log.exception("statement failed")


def _log_with_traceback_and_repr(log: logging.Logger, exc: Exception) -> None:
    log.exception("statement failed: %r", exc)


def _log_with_traceback_and_str(log: logging.Logger, exc: Exception) -> None:
    log.exception("statement failed: %s", str(exc))


def _log_the_exception_as_an_argument(log: logging.Logger, exc: Exception) -> None:
    log.error("statement failed: %s", exc)


def _log_the_repr_without_a_traceback(log: logging.Logger, exc: Exception) -> None:
    log.error("statement failed: %r", exc)


@pytest.mark.parametrize(
    ("cause", "wrapper", "driver_error", "sqlstate"),
    [
        pytest.param(
            _invalid_integer,
            "DataError",
            "InvalidTextRepresentation",
            "22P02",
            id="invalid-integer",
        ),
        pytest.param(
            _unique_violation, "IntegrityError", "UniqueViolation", "23505", id="unique-violation"
        ),
    ],
)
@pytest.mark.parametrize(
    "log_it",
    [
        _log_with_traceback,
        _log_with_traceback_and_repr,
        _log_with_traceback_and_str,
        _log_the_exception_as_an_argument,
        _log_the_repr_without_a_traceback,
    ],
)
def test_a_database_error_is_logged_as_its_type_and_sqlstate_only(
    engine, tmp_path, clean_root_logger, cause, wrapper, driver_error, sqlstate, log_it
) -> None:
    # PostgreSQL puts the offending input into the primary message too (invalid input syntax for
    # type integer: "<value>"), where neither hide_parameters nor the DETAIL rule can reach it.
    path = setup_logging(tmp_path, "api")
    # Built here, not written inline: a logged traceback prints the source line of each frame, so
    # a literal in a frame would end up in the log whatever the formatter hides.
    probe = "ana" + "@brandco.com"
    with engine.connect() as conn:
        try:
            cause(conn, probe)
        except DBAPIError as exc:
            log_it(logging.getLogger("nod.api"), exc)
    _flush()
    content = path.read_text(encoding="utf-8")
    assert "brandco" not in content  # neither the value nor any piece of it
    assert wrapper in content
    assert driver_error in content
    assert sqlstate in content
    assert "[SQL: " in content  # the statement text stays: its values are placeholders


def test_a_traceback_with_a_database_error_keeps_its_frames_but_not_its_messages(
    engine, tmp_path, clean_root_logger
) -> None:
    path = setup_logging(tmp_path, "api")
    probe = "ana" + "@brandco.com"
    try:
        with engine.connect() as conn:
            try:
                _invalid_integer(conn, probe)
            except DBAPIError as exc:
                # An application error that carries the database text in its own message.
                raise RuntimeError("lead import failed: " + str(exc)) from exc
    except RuntimeError:
        logging.getLogger("nod.api").exception("import failed")
    _flush()
    entry = json.loads(path.read_text(encoding="utf-8").strip())
    assert "brandco" not in entry["exc"]
    assert "_invalid_integer" in entry["exc"]  # the frames are still there
    assert "RuntimeError" in entry["exc"]
    assert "DataError" in entry["exc"]
    assert "22P02" in entry["exc"]


def _driver_error(probe: str) -> psycopg.Error:
    """A driver error whose message echoes the input, as PostgreSQL's does. Needs no server."""
    return psycopg.errors.InvalidTextRepresentation(
        f'invalid input syntax for type integer: "{probe}"'
    )


def test_a_database_error_inside_an_exception_group_is_logged_by_type(
    tmp_path, clean_root_logger
) -> None:
    path = setup_logging(tmp_path, "api")
    probe = "ana" + "@brandco.com"
    try:
        raise ExceptionGroup("batch failed", [_driver_error(probe)])
    except ExceptionGroup:
        logging.getLogger("nod.api").exception("batch failed")
    _flush()
    content = path.read_text(encoding="utf-8")
    assert "brandco" not in content
    for expected in ("ExceptionGroup", "InvalidTextRepresentation", "22P02"):
        assert expected in content


def test_named_arguments_and_an_implicit_context_are_covered_too(
    tmp_path, clean_root_logger
) -> None:
    path = setup_logging(tmp_path, "api")
    log = logging.getLogger("nod.api")
    probe = "ana" + "@brandco.com"
    try:
        try:
            raise _driver_error(probe)
        except psycopg.Error as exc:
            log.error("saw %(error)s", {"error": exc})
            raise RuntimeError("import failed")  # noqa: B904 - the implicit chain is the point
    except RuntimeError:
        log.exception("import failed")
    _flush()
    content = path.read_text(encoding="utf-8")
    first, second = (json.loads(line) for line in content.strip().splitlines())
    assert first["msg"] == "saw psycopg.errors.InvalidTextRepresentation (SQLSTATE 22P02)"
    assert "During handling of the above exception, another exception occurred" in second["exc"]
    assert "RuntimeError" in second["exc"]
    assert "InvalidTextRepresentation" in second["exc"]
    assert "brandco" not in content


def test_other_exceptions_are_still_logged_with_their_messages(tmp_path, clean_root_logger) -> None:
    path = setup_logging(tmp_path, "api")
    try:
        raise ValueError("row 7 has no company")
    except ValueError:
        logging.getLogger("nod.api").exception("import failed: %s", "row 7")
    _flush()
    entry = json.loads(path.read_text(encoding="utf-8").strip())
    assert entry["msg"] == "import failed: row 7"
    assert entry["exc"].endswith("ValueError: row 7 has no company")


def test_a_database_error_passed_as_the_message_is_logged_by_type(
    tmp_path, clean_root_logger, engine
) -> None:
    # log.error(exc): the exception is the message itself, with no exc_info and no arguments.
    path = setup_logging(tmp_path, "api")
    probe = "ana" + "@brandco.com"
    with engine.connect() as conn:
        try:
            _unique_violation(conn, probe)
        except DBAPIError as exc:
            logging.getLogger("nod.api").error(exc)
    _flush()
    content = path.read_text(encoding="utf-8")
    assert "brandco" not in content
    assert "IntegrityError" in content
    assert "UniqueViolation" in content
    assert "SQLSTATE 23505" in content


def test_a_database_error_inside_a_container_argument_is_logged_by_type(
    tmp_path, clean_root_logger, engine
) -> None:
    path = setup_logging(tmp_path, "api")
    log = logging.getLogger("nod.api")
    probe = "ana" + "@brandco.com"
    with engine.connect() as conn:
        try:
            _unique_violation(conn, probe)
        except DBAPIError as exc:
            log.error("errs: %s", [exc])
            log.error("errs: %s", {"row": exc})
            log.error("errs: %s", ({"nested": (exc,)},))
    _flush()
    content = path.read_text(encoding="utf-8")
    assert "brandco" not in content
    assert "DETAIL" not in content
    assert content.count("SQLSTATE 23505") == 3


def test_a_statement_error_counts_as_a_database_error() -> None:
    error = StatementError("msg probe", "SELECT 1", {}, ValueError("probe"))
    assert logging_setup._is_database_error(error) is True
