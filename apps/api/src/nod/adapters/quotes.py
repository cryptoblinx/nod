"""What the person wrote, without the mail they answered.

A reply carries our own email under it: its footer says "unsubscribe", its text may say "not
interested" as an example. Classifying that would turn a question into an opt-out, so every
classifier reads `strip(text)` and never the raw text.

Removed: lines that start with `>`; the quoted mail that follows the first "On ... wrote:" or "El
... escribió:" line (possibly wrapped over three lines), "-----Original Message-----" or an Outlook
header block (From / Sent or Date / To within a few lines); and everything from a signature
separator. A reply written below a quote is kept: the first unquoted line after a fully quoted
block starts the reply again, and it is appended to the text above. An unquoted
original (Outlook's, with no `>`) cannot be told from a reply, so it is dropped to its end. The
function never raises: odd input gives an empty string.
"""

import re

__all__ = ["strip"]

MAX_CHARS = 100_000
WINDOW_LINES = 3
WINDOW_CHARS = 500
HEADER_LINES = 4

_QUOTED = re.compile(r"^\s*>")
_ATTRIBUTION_START = re.compile(r"^\s*(on|el)\s", re.IGNORECASE)
_ATTRIBUTION = re.compile(r"^\s*(on|el)\s.{3,400}?\s(wrote|escribi[oó]):\s*$", re.IGNORECASE)
_ORIGINAL = re.compile(
    r"^\s*-{2,}\s*(original message|mensaje original|forwarded message)\s*-{2,}\s*$",
    re.IGNORECASE,
)
_FROM = re.compile(r"^\s*(from|de)\s*:", re.IGNORECASE)
_SENT = re.compile(r"^\s*(sent|date|enviado( el)?|fecha)\s*:", re.IGNORECASE)
_TO = re.compile(r"^\s*(to|para)\s*:", re.IGNORECASE)
_UNDERSCORES = re.compile(r"^\s*_{10,}\s*$")


def _attribution_length(lines: list[str], start: int) -> int:
    """How many lines the "On ... wrote:" line spans from `start`; 0 when there is none."""
    if not _ATTRIBUTION_START.match(lines[start]):
        return 0
    for count in range(1, WINDOW_LINES + 1):
        window = " ".join(part.strip() for part in lines[start : start + count])[:WINDOW_CHARS]
        if _ATTRIBUTION.match(window):
            return count
    return 0


def _is_header_block(lines: list[str], start: int) -> bool:
    if not _FROM.match(lines[start]):
        return False
    following = lines[start + 1 : start + 1 + HEADER_LINES]
    return any(_SENT.match(line) for line in following) and any(
        _TO.match(line) for line in following
    )


def _quote_start(lines: list[str], index: int) -> int:
    """How many lines the marker of a quoted mail spans at `index`; 0 when none starts there."""
    span = _attribution_length(lines, index)
    if span:
        return span
    line = lines[index]
    if _ORIGINAL.match(line) or _UNDERSCORES.match(line) or _is_header_block(lines, index):
        return 1
    return 0


def _strip(text: str) -> str:
    lines = text[:MAX_CHARS].splitlines()
    kept: list[str] = []
    in_quote = False  # past a marker: everything is the quoted mail until a reply resumes
    saw_quoted_line = False
    index = 0
    while index < len(lines):
        line = lines[index]
        if in_quote:
            if _QUOTED.match(line):
                saw_quoted_line = True
            elif line.strip() and saw_quoted_line:
                in_quote = saw_quoted_line = False
                if kept and kept[-1].strip():
                    kept.append("")  # the answer below the quote, set apart from what is above
                continue  # this line is read again as part of the reply
            index += 1
            continue
        if line.rstrip() == "--":
            break
        span = _quote_start(lines, index)
        if span:
            in_quote = True
            index += span
            continue
        if not _QUOTED.match(line):
            kept.append(line)
        index += 1
    return "\n".join(kept).strip()


def strip(text: str) -> str:
    """The reply without quoted lines, the quoted mail, and the signature."""
    if not isinstance(text, str):
        return ""
    try:
        return _strip(text)
    except (RecursionError, ValueError, IndexError):
        return ""
