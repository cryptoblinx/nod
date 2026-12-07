"""The shared constants have one home; no module keeps a private copy that could drift."""

import ast
from pathlib import Path

import pytest

import nod
import nod.constants as c

SOURCE_ROOT = Path(nod.__file__).parent
CONSTANTS_FILE = SOURCE_ROOT / "constants.py"
SHARED_NAMES = frozenset({"FIRST_STEP", "SYSTEM_ACTOR", "OUTREACH_SCHEMA", "LLM_TIMEOUT_SECONDS"})
SOURCES = sorted(path for path in SOURCE_ROOT.rglob("*.py") if path != CONSTANTS_FILE)


def _assigned_names(tree: ast.Module) -> set[str]:
    """Names bound by a top-level assignment, plain, annotated or in a tuple target."""
    names: set[str] = set()
    for node in tree.body:
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            targets = [node.target]
        for target in targets:
            for part in ast.walk(target):
                if isinstance(part, ast.Name):
                    names.add(part.id)
    return names


def test_the_constants_have_their_documented_values() -> None:
    assert (c.FIRST_STEP, c.SYSTEM_ACTOR, c.OUTREACH_SCHEMA) == (1, "system", "outreach")
    assert c.LLM_TIMEOUT_SECONDS == 120


def test_the_checker_sees_every_style_of_top_level_copy() -> None:
    tree = ast.parse("FIRST_STEP = 1\nSYSTEM_ACTOR: str = 'x'\nA, OUTREACH_SCHEMA = 1, 2\n")
    assert _assigned_names(tree) == {"FIRST_STEP", "SYSTEM_ACTOR", "A", "OUTREACH_SCHEMA"}


@pytest.mark.parametrize("path", SOURCES, ids=lambda path: path.relative_to(SOURCE_ROOT).as_posix())
def test_no_module_keeps_a_local_copy_of_a_shared_constant(path: Path) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    assert _assigned_names(tree) & SHARED_NAMES == set()


def test_the_schema_name_reaches_the_metadata_and_the_migration_filter() -> None:
    from nod.db import base, migrate

    assert base.Base.metadata.schema == c.OUTREACH_SCHEMA
    assert migrate.OUTREACH_SCHEMA is c.OUTREACH_SCHEMA  # an import alias, not a second string


@pytest.mark.parametrize("name", ["base", "migrate", "bootstrap"])
def test_the_schema_name_is_never_spelled_out_in_the_db_modules(name: str) -> None:
    tree = ast.parse((SOURCE_ROOT / "db" / f"{name}.py").read_text(encoding="utf-8"))
    literals = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)]
    assert c.OUTREACH_SCHEMA not in literals
