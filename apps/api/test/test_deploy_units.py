"""The Linux server deployment files: systemd units, install/update scripts and the Caddy example.

Nothing here touches a machine: the scripts run only with NOD_INSTALL_DRY_RUN=1 against a temp dir.
"""

import configparser
import os
import shutil
import subprocess  # noqa: S404  (runs our own scripts with fixed arguments)
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
UNITS = REPO / "etc" / "systemd"
SCRIPTS = ("install.sh", "update.sh")
APP_ENV_NAME = "nod.env"
MIGRATIONS_ENV_NAME = "migrations.env"
UNIT_COMMANDS = {
    "nod-api.service": "serve",
    "nod-worker.service": "worker",
}


def _bash() -> str | None:
    """Git's bash on Windows (the WSL launcher in System32 would see other paths), else PATH."""
    if sys.platform == "win32":
        git = shutil.which("git")
        for parent in Path(git).resolve().parents if git else ():
            for relative in ("bin/bash.exe", "usr/bin/bash.exe"):
                if (parent / relative).is_file():
                    return str(parent / relative)
        return None
    return shutil.which("bash")


BASH = _bash()
needs_bash = pytest.mark.skipif(BASH is None, reason="bash is not available")


def _unit(name: str) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str  # type: ignore[assignment,method-assign]  (unit keys are case-sensitive)
    parser.read_string((UNITS / name).read_text(encoding="ascii"))
    return parser


@pytest.mark.parametrize("name", sorted(UNIT_COMMANDS))
def test_systemd_units_are_hardened_and_run_the_cli(name: str) -> None:
    unit = _unit(name)
    service = unit["Service"]
    assert service["User"] == "outreach"
    assert service["ProtectSystem"] == "strict"
    assert service["ReadWritePaths"] == "/srv/outreach/var"
    assert service["Restart"] == "on-failure"
    assert service["RestartSec"] == "10"
    assert service["WorkingDirectory"] == "/srv/outreach"
    assert service["ExecStart"] == (
        f"/srv/outreach/apps/api/.venv/bin/python -m nod.cli {UNIT_COMMANDS[name]}"
    )
    assert service["NoNewPrivileges"] == "yes"
    assert service["PrivateTmp"] == "yes"
    assert "network-online.target" in unit["Unit"]["After"].split()
    assert unit["Install"]["WantedBy"] == "multi-user.target"


@pytest.mark.parametrize("name", sorted(UNIT_COMMANDS))
def test_units_read_no_environment_file_and_hold_no_secret(name: str) -> None:
    text = (UNITS / name).read_text(encoding="ascii")
    assert "EnvironmentFile" not in text
    assert "NOD_" not in text
    assert "password" not in text.lower()


def test_exactly_two_units_ship() -> None:
    assert sorted(path.name for path in UNITS.iterdir()) == sorted(UNIT_COMMANDS)


def test_caddy_example_serves_only_the_unsubscribe_route() -> None:
    text = (REPO / "etc" / "caddy" / "Caddyfile.example").read_text(encoding="ascii")
    lines = [line.strip() for line in text.splitlines() if not line.strip().startswith("#")]
    code = "\n".join(lines)
    assert "{$NOD_PUBLIC_HOST} {" in code
    assert "handle /u/* {" in code
    assert "reverse_proxy 127.0.0.1:8400" in code
    assert "header_up Host {host}" in code
    assert "respond 404" in code
    assert code.count("reverse_proxy") == 1
    assert "access" not in code  # the token is in the path: no access log


@pytest.mark.parametrize("name", SCRIPTS)
def test_scripts_are_ascii_lf_and_strict(name: str) -> None:
    raw = (REPO / "bin" / name).read_bytes()
    raw.decode("ascii")
    assert b"\r" not in raw
    assert raw.startswith(b"#!/usr/bin/env bash\n")
    assert b"set -euo pipefail" in raw
    shared = (REPO / "lib" / "deploy.sh").read_bytes()
    shared.decode("ascii")
    assert b"\r" not in shared


@needs_bash
@pytest.mark.parametrize("path", ["bin/install.sh", "bin/update.sh", "lib/deploy.sh"])
def test_scripts_parse_with_bash(path: str) -> None:
    done = subprocess.run(  # noqa: S603
        [BASH, "-n", path], cwd=REPO, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr


def _run(script: str, root: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "NOD_INSTALL_DRY_RUN": "1"}
    return subprocess.run(  # noqa: S603
        [BASH, (REPO / "bin" / script).as_posix(), "--root", root.as_posix(), *extra],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _tree(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


def _with_env_files(root: Path) -> None:
    (root / "etc").mkdir(parents=True)
    (root / "etc" / APP_ENV_NAME).write_text("# placeholder\n", encoding="ascii")
    (root / "etc" / MIGRATIONS_ENV_NAME).write_text("# placeholder\n", encoding="ascii")


@needs_bash
@pytest.mark.parametrize("script", SCRIPTS)
def test_script_refuses_without_the_app_env_file(script: str, tmp_path: Path) -> None:
    done = _run(script, tmp_path)
    assert done.returncode != 0
    assert "bootstrap-db" in done.stderr
    assert "==>" not in done.stdout  # it stopped before the first step
    assert _tree(tmp_path) == []


@needs_bash
def test_install_refuses_without_the_owner_env_file(tmp_path: Path) -> None:
    (tmp_path / "etc").mkdir()
    (tmp_path / "etc" / APP_ENV_NAME).write_text("# placeholder\n", encoding="ascii")
    done = _run("install.sh", tmp_path)
    assert done.returncode != 0
    assert MIGRATIONS_ENV_NAME in done.stderr


@needs_bash
def test_install_dry_run_prints_every_step_and_changes_nothing(tmp_path: Path) -> None:
    _with_env_files(tmp_path)
    before = _tree(tmp_path)
    done = _run("install.sh", tmp_path)
    assert done.returncode == 0, done.stderr
    out = done.stdout
    ordered = [
        "useradd --system",
        "uv sync --frozen --no-dev",
        "npm ci",
        "npm run build",
        "nod.cli migrate",
        "admin-exists",
        "nod-api.service",
        "nod-worker.service",
        "systemctl daemon-reload",
        "systemctl enable",
    ]
    positions = [out.find(step) for step in ordered]
    assert all(position >= 0 for position in positions), (ordered, out)
    assert positions == sorted(positions)
    assert _tree(tmp_path) == before
    assert "NOD_" not in out  # no variable value, no secret


@needs_bash
def test_install_dry_run_never_hands_the_owner_login_to_the_service_user(tmp_path: Path) -> None:
    _with_env_files(tmp_path)
    out = _run("install.sh", tmp_path).stdout
    migrate_lines = [line for line in out.splitlines() if "nod.cli migrate" in line]
    assert migrate_lines
    assert all("runuser" not in line for line in migrate_lines)
    chmod_lines = [line for line in out.splitlines() if MIGRATIONS_ENV_NAME in line]
    assert any("600" in line for line in chmod_lines)


@needs_bash
def test_update_dry_run_pulls_builds_migrates_and_restarts_in_order(tmp_path: Path) -> None:
    _with_env_files(tmp_path)
    before = _tree(tmp_path)
    done = _run("update.sh", tmp_path)
    assert done.returncode == 0, done.stderr
    out = done.stdout
    ordered = [
        "pull --ff-only",
        "uv sync --frozen --no-dev",
        "npm ci",
        "npm run build",
        "nod.cli migrate",
        "systemctl daemon-reload",
        "systemctl restart nod-api nod-worker",
        "systemctl is-active",
    ]
    positions = [out.find(step) for step in ordered]
    assert all(position >= 0 for position in positions), (ordered, out)
    assert positions == sorted(positions)
    assert _tree(tmp_path) == before


@needs_bash
def test_a_root_other_than_srv_outreach_is_dry_run_only(tmp_path: Path) -> None:
    _with_env_files(tmp_path)
    env = {k: v for k, v in os.environ.items() if k != "NOD_INSTALL_DRY_RUN"}
    done = subprocess.run(  # noqa: S603
        [BASH, (REPO / "bin" / "install.sh").as_posix(), "--root", tmp_path.as_posix()],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode != 0
    assert "/srv/outreach" in done.stderr


# --- Root never runs an interpreter or packages the services could change ------------------


@needs_bash
@pytest.mark.parametrize("script", SCRIPTS)
def test_root_builds_the_environment_from_a_tools_folder_outside_var(
    script: str, tmp_path: Path
) -> None:
    _with_env_files(tmp_path)
    done = _run(script, tmp_path)
    assert done.returncode == 0, done.stderr
    out = done.stdout
    tools = f"{tmp_path.as_posix()}/.tools"
    [sync] = [line for line in out.splitlines() if "uv sync" in line]
    assert "runuser" not in sync  # root runs uv: the cache it reads is root's alone
    assert f"UV_PYTHON_INSTALL_DIR={tools}/python" in sync
    assert f"UV_CACHE_DIR={tools}/uv-cache" in sync
    assert "UV_LINK_MODE=copy" in sync  # the venv never shares a file with the cache
    assert "UV_PYTHON_PREFERENCE=only-managed" in sync
    lines = out.splitlines()
    made = next(i for i, line in enumerate(lines) if f"-m 755 {tools} " in line)
    assert "-o root -g root" in lines[made] and made < lines.index(sync)
    assert f"chown -R root:root {tools}" in out
    assert f"chown -R root:root {tmp_path.as_posix()}/apps/api/.venv" in out
    assert "/var/python" not in out and "/var/cache/uv" not in out


@pytest.mark.parametrize("name", sorted(UNIT_COMMANDS))
def test_the_units_cannot_write_the_interpreter_root_runs(name: str) -> None:
    service = _unit(name)["Service"]
    writable = service["ReadWritePaths"].split()
    assert service["ProtectSystem"] == "strict"
    for protected in ("/srv/outreach/.tools", "/srv/outreach/apps/api/.venv"):
        assert not any(
            protected == w or protected.startswith(w.rstrip("/") + "/") for w in writable
        )


def test_the_web_install_runs_no_lifecycle_scripts() -> None:
    """`npm ci` runs as the service user over the tree it owns, before root migrates, so a
    package's install hook must not run there. `npm run build` is a script of ours, not a hook."""
    lines = (REPO / "lib" / "deploy.sh").read_text(encoding="ascii").splitlines()
    installs = [line for line in lines if " npm ci" in line or " npm install" in line]
    assert installs, "the web install moved: update this test"
    assert all("--ignore-scripts" in line for line in installs), installs
