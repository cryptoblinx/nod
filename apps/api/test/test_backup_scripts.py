"""bin/backup.sh and bin/restore.sh: the server wrappers around `nod backup|restore`.

Nothing here touches a machine or a database: the scripts run only with NOD_INSTALL_DRY_RUN=1
against a temp dir, where they print what they would run.
"""

import subprocess  # noqa: S404  (runs our own scripts with fixed arguments)
from pathlib import Path

import pytest
from test_deploy_units import BASH, REPO, _run, _tree, _with_env_files, needs_bash

SCRIPTS = ("backup.sh", "restore.sh")


@pytest.mark.parametrize("name", SCRIPTS)
def test_scripts_are_ascii_lf_and_strict(name: str) -> None:
    raw = (REPO / "bin" / name).read_bytes()
    raw.decode("ascii")
    assert b"\r" not in raw
    assert raw.startswith(b"#!/usr/bin/env bash\n")
    assert b"set -euo pipefail" in raw


@needs_bash
@pytest.mark.parametrize("name", SCRIPTS)
def test_scripts_parse_with_bash(name: str) -> None:
    done = subprocess.run(  # noqa: S603
        [BASH, "-n", f"bin/{name}"], cwd=REPO, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr


@needs_bash
@pytest.mark.parametrize(
    ("script", "extra"),
    [("backup.sh", ()), ("restore.sh", ("some.dump", "--database", "scratch"))],
)
def test_script_refuses_without_the_env_files(script: str, extra, tmp_path: Path) -> None:
    done = _run(script, tmp_path, *extra)
    assert done.returncode != 0
    assert "bootstrap-db" in done.stderr
    assert "==>" not in done.stdout  # it stopped before the first step
    assert _tree(tmp_path) == []


@needs_bash
def test_backup_dry_run_dumps_as_root_into_var_backups_and_changes_nothing(
    tmp_path: Path,
) -> None:
    _with_env_files(tmp_path)
    before = _tree(tmp_path)

    done = _run("backup.sh", tmp_path)

    assert done.returncode == 0, done.stderr
    out = done.stdout
    root = tmp_path.as_posix()
    assert "would require root" in out
    # The folder is root's and closed to everybody else: a dump holds the leads' data.
    assert f"install -d -o root -g root -m 700 {root}/var/backups" in out
    assert f"nod.cli backup --out {root}/var/backups --keep 14" in out
    assert "runuser" not in out  # never as the service user: the owner login is root's
    assert out.find("install -d") < out.find("nod.cli backup")
    assert _tree(tmp_path) == before


@needs_bash
def test_backup_takes_how_many_dumps_to_keep(tmp_path: Path) -> None:
    _with_env_files(tmp_path)

    done = _run("backup.sh", tmp_path, "--keep", "30")

    assert done.returncode == 0, done.stderr
    assert "--keep 30" in done.stdout


@needs_bash
@pytest.mark.parametrize("keep", ["0", "many", "-3", "1; rm -rf /"])
def test_backup_refuses_a_keep_that_is_not_a_positive_number(keep: str, tmp_path: Path) -> None:
    _with_env_files(tmp_path)

    done = _run("backup.sh", tmp_path, "--keep", keep)

    assert done.returncode != 0
    assert "--keep" in done.stderr
    assert "nod.cli" not in done.stdout


@needs_bash
def test_restore_dry_run_passes_the_dump_and_the_database(tmp_path: Path) -> None:
    _with_env_files(tmp_path)
    before = _tree(tmp_path)

    done = _run(
        "restore.sh",
        tmp_path,
        "/srv/outreach/var/backups/outreach-x.dump",
        "--database",
        "scratch",
    )

    assert done.returncode == 0, done.stderr
    assert (
        "nod.cli restore /srv/outreach/var/backups/outreach-x.dump --database scratch"
        in done.stdout
    )
    assert "systemctl" not in done.stdout  # it never writes over a schema: nothing to stop
    assert _tree(tmp_path) == before


@needs_bash
@pytest.mark.parametrize(
    "extra",
    [
        (),
        ("backups/outreach-x.dump",),
        ("--database", "scratch"),
        ("backups/a.dump", "backups/b.dump", "--database", "scratch"),
        ("backups/a.dump", "--database"),
    ],
)
def test_restore_needs_one_dump_and_the_database_typed_out(extra, tmp_path: Path) -> None:
    _with_env_files(tmp_path)

    done = _run("restore.sh", tmp_path, *extra)

    assert done.returncode != 0
    assert "usage" in done.stderr
    assert "nod.cli" not in done.stdout


@needs_bash
def test_restore_makes_a_relative_dump_path_absolute_before_it_changes_folder(
    tmp_path: Path,
) -> None:
    """The command runs from the install folder: a relative path would be read from there."""
    _with_env_files(tmp_path)

    done = _run("restore.sh", tmp_path, "backups/outreach-x.dump", "--database", "scratch")

    assert done.returncode == 0, done.stderr
    [line] = [text for text in done.stdout.splitlines() if "nod.cli restore" in text]
    path = line.split("nod.cli restore ", 1)[1].split(" --database", 1)[0]
    assert path.startswith("/")
    assert path.endswith("/backups/outreach-x.dump")
    assert path != "/backups/outreach-x.dump"  # the folder it was called from comes first
