"""JSON-lines logging. Every line passes through redact(), so secrets never reach disk.

Lead data is the other thing that must not reach disk. Two channels carry it into a log:

- A database error. PostgreSQL echoes the offending input in the primary message
  (invalid input syntax for type integer: "<value>") and in DETAIL and CONTEXT lines, so the
  message text of such an error is never safe. JsonFormatter logs a database error as its type and
  SQLSTATE (plus the statement text, whose values are placeholders), whether it arrives as
  exc_info, as the message itself, or as a log argument (also inside a list, tuple, set or dict
  argument), and whether or not the message text was also pasted into the message with str() or
  repr() while the exception is being logged. One case cannot be caught: a
  message built from str(exc) with no exc_info and no exception object among the arguments, so
  the formatter never sees the exception. Log a database error with logger.exception() or pass
  the exception itself as the argument.
- A request. DropQueryStrings keeps the query string of every access line out of the log.
"""

import json
import logging
import re
import sys
import traceback
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from types import TracebackType

from psycopg import Error as DriverError
from sqlalchemy.exc import StatementError

from nod.adapters.http import silence_http_logs

REDACTED = "[REDACTED]"
MAX_LOG_BYTES = 5 * 1024 * 1024
LOG_BACKUPS = 5
_MARK = "_nod"

_SENSITIVE_KEY_NAMES = "password|passwd|pwd|secret|token|api[-_]?key"
# Start at the beginning of an identifier, so prefixed keys (db_password, x-api-key) match.
_KEY_PREFIX = r"(?<![\w-])[\w-]*?"
_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    # Linear time: anchor on a run start (not \b), and end the password at the next "://".
    (
        re.compile(
            r"((?<![\w+.-])[a-z][a-z0-9+.-]*://[^:/@\s]*:)(?:(?!://)[^@\s])+(@)",
            re.IGNORECASE,
        ),
        rf"\g<1>{REDACTED}\g<2>",
    ),
    (re.compile(r"(\bbearer\s+)[A-Za-z0-9._~+/=-]+", re.IGNORECASE), rf"\g<1>{REDACTED}"),
    (
        re.compile(
            rf"""({_KEY_PREFIX}(?:{_SENSITIVE_KEY_NAMES})["']?\s*[:=]\s*["']?)[^\s"',;&}}]+""",
            re.IGNORECASE,
        ),
        rf"\g<1>{REDACTED}",
    ),
    # PostgreSQL echoes row values in an error's DETAIL and CONTEXT lines (the duplicate key, the
    # JSON being parsed). Match anywhere, not only at a line start, and run to the end of the line:
    # repr(exc) and a flattened str(exc) turn the line break into the two characters \n, which
    # ends the line here too. Linear time: the lookahead only inspects two characters.
    (re.compile(r"(DETAIL|CONTEXT):(?:(?!\\[nr])[^\n\r])*"), rf"\g<1>: {REDACTED}"),
)


def redact(text: str) -> str:
    for pattern, replacement in _RULES:
        text = pattern.sub(replacement, text)
    return text


def _is_database_error(exc: BaseException) -> bool:
    return isinstance(exc, StatementError | DriverError)


def _related(exc: BaseException) -> Iterator[BaseException]:
    """exc and every exception reachable from it: causes, contexts, group members, driver errors."""
    pending = [exc]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        pending.extend(e for e in (current.__cause__, current.__context__) if e is not None)
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
        if isinstance(current, StatementError) and current.orig is not None:
            pending.append(current.orig)


def _database_errors(exc: BaseException) -> list[BaseException]:
    return [error for error in _related(exc) if _is_database_error(error)]


def _type_name(exc: BaseException) -> str:
    cls = type(exc)
    if cls.__module__ in ("builtins", "__main__"):
        return cls.__qualname__
    return f"{cls.__module__}.{cls.__qualname__}"


def _safe_label(exc: BaseException) -> str:
    """What may be logged of an exception: its type, and for a database error its SQLSTATE and the
    statement text (with hide_parameters it holds placeholders, not values). Never its message."""
    details: list[str] = []
    driver = exc.orig if isinstance(exc, StatementError) else exc
    if driver is not None and driver is not exc:
        details.append(_type_name(driver))
    sqlstate = getattr(driver, "sqlstate", None) if driver is not None else None
    if sqlstate and _is_database_error(driver):
        details.append(f"SQLSTATE {sqlstate}")
    label = _type_name(exc) + (f" ({', '.join(details)})" if details else "")
    if isinstance(exc, StatementError) and exc.statement:
        label += f"\n[SQL: {exc.statement}]"
    if isinstance(exc, BaseExceptionGroup):
        label += " [" + ", ".join(_safe_label(member) for member in exc.exceptions) + "]"
    return label


class _SafeText:
    """Stands in for an exception among a log call's arguments: str() and repr() give the label."""

    __slots__ = ("_label",)

    def __init__(self, label: str) -> None:
        self._label = label

    def __str__(self) -> str:
        return self._label

    __repr__ = __str__


_MAX_CONTAINER_DEPTH = 5


def _safe_argument(arg: object, depth: int = 0) -> object:
    """arg with every database error in it swapped for its safe label. Lists, tuples, sets and
    the values of dicts are searched down to _MAX_CONTAINER_DEPTH levels; a container holding no
    database error comes back as the same object, one that holds one comes back as a copy."""
    if isinstance(arg, BaseException):
        return _SafeText(_safe_label(arg)) if _database_errors(arg) else arg
    if depth >= _MAX_CONTAINER_DEPTH:
        return arg
    if isinstance(arg, dict):
        safe_values = {key: _safe_argument(value, depth + 1) for key, value in arg.items()}
        unchanged = all(safe_values[key] is value for key, value in arg.items())
        return arg if unchanged else safe_values
    if isinstance(arg, list | tuple | set | frozenset):
        safe_items = [_safe_argument(item, depth + 1) for item in arg]
        if all(safe is item for safe, item in zip(safe_items, arg, strict=True)):
            return arg
        return type(arg)(safe_items) if type(arg) in (list, tuple, set, frozenset) else safe_items
    return arg


def _safe_arguments(args: Mapping[str, object] | tuple[object, ...]) -> object:
    if isinstance(args, Mapping):
        return {key: _safe_argument(value) for key, value in args.items()}
    return tuple(_safe_argument(arg) for arg in args)


def _without_database_text(message: str, exc: BaseException) -> str:
    """Swap the str() and repr() of every database error behind exc for its safe label, for a
    handler that pasted the error into the message while also passing exc_info."""
    replacements: dict[str, str] = {}
    for error in _database_errors(exc):
        label = _safe_label(error)
        for text in (str(error), repr(error)):
            if text:
                replacements[text] = label
    # Longest first: a wrapper's text contains the text of the error it wraps.
    for text in sorted(replacements, key=len, reverse=True):
        message = message.replace(text, replacements[text])
    return message


def _safe_message(record: logging.LogRecord) -> str:
    # log.error(exc) makes the exception the message itself, with nothing else to catch it.
    message = str(_safe_argument(record.msg))
    if record.args:
        message = message % _safe_arguments(record.args)
    exc = record.exc_info[1] if record.exc_info else None
    return _without_database_text(message, exc) if exc is not None else message


_CAUSE_LINK = "\nThe above exception was the direct cause of the following exception:\n\n"
_CONTEXT_LINK = "\nDuring handling of the above exception, another exception occurred:\n\n"


def _traceback_block(exc: BaseException) -> str:
    frames = traceback.format_tb(exc.__traceback__)
    header = "Traceback (most recent call last):\n" if frames else ""
    return header + "".join(frames) + _safe_label(exc) + "\n"


def _traceback_without_messages(exc: BaseException) -> str:
    """The traceback traceback.format_exception() gives, but the closing 'Type: message' line of
    every exception in the chain is replaced by its safe label. Frames, their order and the
    sentences that join the chain are unchanged."""
    chain: list[tuple[BaseException, str]] = []  # newest first, with the link to the next older
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        older: BaseException | None = None
        link = ""
        if current.__cause__ is not None:
            older, link = current.__cause__, _CAUSE_LINK
        elif current.__context__ is not None and not current.__suppress_context__:
            older, link = current.__context__, _CONTEXT_LINK
        chain.append((current, link))
        current = older
    parts: list[str] = []
    for index in range(len(chain) - 1, -1, -1):
        parts.append(_traceback_block(chain[index][0]))
        if index > 0:
            parts.append(chain[index - 1][1])
    return "".join(parts).rstrip("\n")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": redact(_safe_message(record)),
        }
        if record.exc_info:
            entry["exc"] = redact(self.formatException(record.exc_info))
        return json.dumps(entry, ensure_ascii=False)

    def formatException(
        self,
        ei: tuple[type[BaseException], BaseException, TracebackType | None]
        | tuple[None, None, None],
    ) -> str:
        exc = ei[1]
        # One database error anywhere in the chain makes every message in it unsafe: an
        # application error raised from it often carries its text.
        if exc is not None and _database_errors(exc):
            return _traceback_without_messages(exc)
        return super().formatException(ei)


ACCESS_LOGGER = "uvicorn.access"
# uvicorn logs (client, method, path with query string, http version, status code).
_ACCESS_TARGET = 2


class DropQueryStrings(logging.Filter):
    """uvicorn's access log prints each request's path with its query string, and lead searches
    travel in the query (GET /api/leads?q=...). Keep the path, drop the query."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name != ACCESS_LOGGER:
            return True
        args = record.args
        if isinstance(args, tuple) and len(args) > _ACCESS_TARGET:
            # Split the argument itself: a pattern over the finished line cannot tell where the
            # query ends once it holds a quote or a space.
            target = str(args[_ACCESS_TARGET]).partition("?")[0]
            record.args = (*args[:_ACCESS_TARGET], target, *args[_ACCESS_TARGET + 1 :])
        else:
            # Not the line uvicorn writes today: keep only what precedes the first question mark.
            record.msg = record.getMessage().partition("?")[0]
            record.args = None
        return True


def setup_logging(log_dir: Path, name: str, level: int = logging.INFO) -> Path:
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / f"{name}.log"
    root = logging.getLogger()
    for handler in [h for h in root.handlers if getattr(h, _MARK, False)]:
        root.removeHandler(handler)
        handler.close()
    file_handler = RotatingFileHandler(
        path, maxBytes=MAX_LOG_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8"
    )
    stream_handler = logging.StreamHandler(sys.stderr)
    for handler in (file_handler, stream_handler):
        handler.setFormatter(JsonFormatter())
        handler.addFilter(DropQueryStrings())
        setattr(handler, _MARK, True)
        root.addHandler(handler)
    root.setLevel(level)
    silence_http_logs()  # httpx logs every request URL at INFO: ours carry mailbox addresses
    return path
