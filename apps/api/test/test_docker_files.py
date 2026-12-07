"""The container files keep the panel off public addresses and private files out of the image."""

import re

from nod.config import REPO_ROOT

COMPOSE = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
DOCKERFILE = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
IGNORED = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
ENTRYPOINT = (REPO_ROOT / "bin" / "docker-entrypoint.sh").read_bytes()


def _published_ports() -> list[str]:
    """Every entry under a `ports:` key of the compose file."""
    ports: list[str] = []
    inside = False
    for line in COMPOSE.splitlines():
        stripped = line.strip()
        if stripped == "ports:":
            inside = True
        elif inside and stripped.startswith("- "):
            ports.append(stripped[2:].strip().strip('"'))
        elif stripped:
            inside = False
    return ports


def test_the_only_published_port_is_the_panel_on_loopback() -> None:
    assert _published_ports() == ["127.0.0.1:${NOD_PORT:-8400}:8400"]


def test_the_database_publishes_no_port() -> None:
    assert "5432:" not in COMPOSE


def test_the_image_sets_the_container_flag_and_runs_as_its_own_user() -> None:
    assert re.search(r"^\s*NOD_CONTAINER=1 \\$", DOCKERFILE, re.MULTILINE)
    assert re.search(r"^USER nod$", DOCKERFILE, re.MULTILINE)
    # The flag is the image's alone: the compose file must not be what turns it on.
    assert "NOD_CONTAINER" not in COMPOSE


def test_only_the_local_folder_of_settings_files_is_mounted() -> None:
    assert "./etc/local:/app/etc/local:ro" in COMPOSE
    assert "./etc:/" not in COMPOSE


def test_settings_secrets_and_runtime_data_stay_out_of_the_build_context() -> None:
    for entry in (
        ".git",
        "var",
        "etc/*.env",
        "**/*.env",
        "etc/local",
        "**/node_modules",
        "**/.venv",
    ):
        assert entry in IGNORED, entry


def test_the_image_copies_named_paths_only() -> None:
    # No `COPY . .`: a new private file in the tree must not reach the image by default.
    sources = re.findall(r"^COPY (?!--from)(.+) \S+$", DOCKERFILE, re.MULTILINE)
    assert sources
    assert all(not re.fullmatch(r"\.?/?", source.strip()) for source in sources)


def test_the_entrypoint_is_a_posix_script_with_lf_endings() -> None:
    assert ENTRYPOINT.startswith(b"#!/bin/sh\n")
    assert b"\r" not in ENTRYPOINT
    assert ENTRYPOINT.isascii()
