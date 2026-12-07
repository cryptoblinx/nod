"""Guard: nothing from the author's runtime or AI-harness tooling may be tracked in git."""

import os
import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]

# Forbidden as a path component anywhere in the tree.
FORBIDDEN_ANYWHERE = (".claude", ".superpowers")
# Forbidden as a file name anywhere in the tree.
FORBIDDEN_FILENAMES = ("CLAUDE.md",)
# Forbidden as a path component only under apps/ (the root .github/workflows CI folder is fine).
FORBIDDEN_UNDER_APPS = ("logs", "var", "workflows")

FORBIDDEN_PATHS = FORBIDDEN_ANYWHERE + FORBIDDEN_FILENAMES + FORBIDDEN_UNDER_APPS


def tracked_files() -> list[Path]:
    """Repo-relative paths of every file git tracks (or has staged)."""
    out = subprocess.run(
        ["git", "ls-files", "-z"],  # noqa: S607
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [Path(name) for name in out.split("\0") if name]


def is_forbidden(path: Path) -> bool:
    """True when a tracked path belongs to the author's runtime or AI-harness tooling."""
    parts = set(path.parts)
    if parts & set(FORBIDDEN_ANYWHERE) or path.name in FORBIDDEN_FILENAMES:
        return True
    return path.parts[:1] == ("apps",) and bool(parts & set(FORBIDDEN_UNDER_APPS))


def test_tracked_files_listing_is_not_vacuous():
    files = tracked_files()
    assert files
    assert Path("LICENSE") in files


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("apps/api/src/x/.claude/a.json", True),
        ("docs/CLAUDE.md", True),
        ("apps/web/logs/x.json", True),
        ("apps/api/var/a", True),
        (".github/workflows/api.yml", False),
        ("apps/api/src/nod/config.py", False),
    ],
)
def test_is_forbidden(path: str, expected: bool):
    assert is_forbidden(Path(path)) is expected


def test_no_runtime_or_harness_files_are_tracked():
    files = tracked_files()
    assert files
    bad = [p.as_posix() for p in files if is_forbidden(p)]
    assert bad == []


# What must never be in the tree, whoever runs the project: an address on a private mesh network
# or in the carrier-grade NAT range, and a personal mailbox.
DENY = [
    r"ts\.net\b",
    r"\b100\.\d+\.\d+\.\d+\b",
    r"@gmail\.com",
]
# A maintainer's own list (names, companies, hosts), one regular expression per line, kept outside
# the repository so that the list itself gives nothing away.
PRIVATE_DENY_FILE = "NOD_HYGIENE_DENY_FILE"

# Tracked files that are not UTF-8 text. Anything else that fails to decode fails the scan.
BINARY_ALLOW: set[str] = set()


def private_patterns() -> list[str]:
    path = os.environ.get(PRIVATE_DENY_FILE, "").strip()
    if not path:
        return []
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.startswith("#")]


def scan(files: list[Path], patterns: list[str], skip: set[str]) -> list[str]:
    """Return "path:line: pattern" for every denied pattern in a file's path or text.

    A path hit is reported as line 0. A file that is not UTF-8 text fails unless it is listed
    in BINARY_ALLOW.
    """
    compiled = [(p, re.compile(p)) for p in patterns]
    hits: list[str] = []
    for path in files:
        name = path.as_posix()
        if name in skip:
            continue
        hits.extend(f"{name}:0: {p}" for p, rx in compiled if rx.search(name))
        if name in BINARY_ALLOW:
            continue
        try:
            text = (REPO_ROOT / path).read_text(encoding="utf-8")
        except UnicodeDecodeError:
            hits.append(f"{name}:0: not UTF-8 text (add to BINARY_ALLOW if it is a real binary)")
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            hits.extend(f"{name}:{lineno}: {p}" for p, rx in compiled if rx.search(line))
    return hits


def places(files: list[Path], patterns: list[str], skip: set[str]) -> list[str]:
    """`scan` without the pattern: "path:line" for every hit, each place once."""
    found: set[str] = set()
    for pattern in patterns:
        tail = len(f": {pattern}")
        found.update(hit[:-tail] for hit in scan(files, [pattern], skip))
    return sorted(found)


def test_no_private_address_or_personal_mailbox_in_tracked_text():
    files = tracked_files()
    assert files
    # This file spells the patterns it scans for.
    skip = {"LICENSE", "apps/api/test/test_repo_hygiene.py"}
    assert scan(files, DENY, skip) == []


def test_no_pattern_of_the_private_list_in_tracked_text():
    patterns = private_patterns()
    if not patterns:
        pytest.skip(f"{PRIVATE_DENY_FILE} is not set")
    # The places only, never the patterns: a log of this test must not print the list.
    assert places(tracked_files(), patterns, skip={"LICENSE"}) == []


def test_the_private_list_is_read_from_the_named_file(tmp_path, monkeypatch):
    listing = tmp_path / "deny.txt"
    listing.write_text("# a comment\n\n(?i)acme\\s*corp\n", encoding="utf-8")
    monkeypatch.setenv(PRIVATE_DENY_FILE, str(listing))
    sample = tmp_path / "sample.txt"
    sample.write_text("made at Acme Corp\n", encoding="utf-8")

    assert private_patterns() == [r"(?i)acme\s*corp"]
    assert scan([sample], private_patterns(), skip=set())


def test_without_the_variable_there_is_no_private_list(monkeypatch):
    monkeypatch.delenv(PRIVATE_DENY_FILE, raising=False)
    assert private_patterns() == []


# What the first version of this code was wired to and no longer is: a CRM and a chat tool. The
# patterns match inside identifiers too.
OLD_INTEGRATIONS = [r"(?i)\bcrm\b", r"(?i)slack"]


def test_no_old_integration_remains():
    skip = {"apps/api/test/test_repo_hygiene.py"}
    assert scan(tracked_files(), OLD_INTEGRATIONS, skip=skip) == []


def test_binary_allow_lists_only_tracked_files_that_are_not_text():
    tracked = {p.as_posix() for p in tracked_files()}
    assert BINARY_ALLOW <= tracked
    for name in BINARY_ALLOW:
        with pytest.raises(UnicodeDecodeError):
            (REPO_ROOT / name).read_text(encoding="utf-8")
