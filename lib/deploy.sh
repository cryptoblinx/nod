#!/usr/bin/env bash
# Shared by bin/install.sh and bin/update.sh (a Linux server). Sourced, never run. ASCII only.
#
# NOD_INSTALL_DRY_RUN=1 prints every step as "[dry-run] ..." and changes nothing: it is how the
# tests (and a nervous operator) look at a run first. No function here prints a variable's value
# from the app settings: the app's secrets are only ever read by the app itself.

NOD_DEFAULT_ROOT="/srv/outreach"
NOD_USER="outreach"
NOD_UNIT_DIR="/etc/systemd/system"
NOD_UNITS=(nod-api nod-worker)
NOD_HEALTH_URL="http://127.0.0.1:8400/api/health"
NOD_NODE_MIN_MAJOR=22
# The uv-managed Python and the uv cache: root's, readable by all, outside var/.
NOD_TOOLS_NAME=".tools"

NOD_ROOT="$NOD_DEFAULT_ROOT"
NOD_DRY=0
if [ "${NOD_INSTALL_DRY_RUN:-0}" = "1" ]; then
    NOD_DRY=1
fi

nod_die() {
    printf 'error: %s\n' "$*" >&2
    exit 1
}

nod_step() {
    printf '==> %s\n' "$*"
}

# Run a command, or only print it in a dry run. %q quotes each argument the way a shell reads it.
nod_run() {
    if [ "$NOD_DRY" = "1" ]; then
        printf '[dry-run]'
        printf ' %q' "$@"
        printf '\n'
        return 0
    fi
    "$@"
}

# Run a command as the service user, with a home inside var/ so npm has somewhere to write.
nod_as_app() {
    nod_run runuser -u "$NOD_USER" -- env \
        "HOME=$NOD_ROOT/var/home" \
        "npm_config_cache=$NOD_ROOT/var/cache/npm" \
        "$@"
}

nod_tools() {
    printf '%s' "$NOD_ROOT/$NOD_TOOLS_NAME"
}

# Root runs `migrate` with the interpreter and the packages uv installs, so the services must not
# be able to change either: uv runs as root, keeps the Python and its cache in .tools
# (root:root, 755, outside var/, the only place the units may write), copies the packages into the
# environment instead of linking them to the cache, and the environment stays root's.
nod_as_root_uv() {
    local tools
    tools="$(nod_tools)"
    nod_run env -C "$NOD_ROOT/apps/api" \
        "UV_PYTHON_INSTALL_DIR=$tools/python" \
        "UV_CACHE_DIR=$tools/uv-cache" \
        "UV_PYTHON_PREFERENCE=only-managed" \
        "UV_LINK_MODE=copy" \
        "UV_COMPILE_BYTECODE=1" \
        "$@"
}

# Give these paths back to root (each that exists; all of them in a dry run).
nod_root_owned() {
    local path
    for path in "$@"; do
        if [ "$NOD_DRY" = "1" ] || [ -e "$path" ]; then
            nod_run chown -R root:root "$path"
        fi
    done
}

nod_parse_args() {
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --root)
                [ "$#" -ge 2 ] || nod_die "--root needs a directory"
                NOD_ROOT="${2%/}"
                shift 2
                ;;
            -h | --help)
                printf 'usage: %s [--root DIR]\nAO_INSTALL_DRY_RUN=1 prints the steps and changes nothing.\n' "$0"
                exit 0
                ;;
            *)
                nod_die "unknown argument: $1"
                ;;
        esac
    done
    if [ "$NOD_DRY" != "1" ] && [ "$NOD_ROOT" != "$NOD_DEFAULT_ROOT" ]; then
        nod_die "the units are written for $NOD_DEFAULT_ROOT: --root is only for NOD_INSTALL_DRY_RUN=1"
    fi
}

nod_require_root_user() {
    if [ "$NOD_DRY" = "1" ]; then
        printf '[dry-run] would require root (id -u = 0)\n'
        return 0
    fi
    [ "$(id -u)" -eq 0 ] || nod_die "run as root (sudo bin/$1)"
}

# The two files bootstrap-db writes must exist before anything is built or started.
nod_require_bootstrap_files() {
    [ -f "$NOD_ROOT/etc/nod.env" ] ||
        nod_die "$NOD_ROOT/etc/ has no app settings file: run 'nod bootstrap-db' first (docs/linux-server.md, step 2)"
    [ -f "$NOD_ROOT/etc/migrations.env" ] ||
        nod_die "$NOD_ROOT/etc/migrations.env is missing: it is written by 'nod bootstrap-db' (docs/linux-server.md, step 2)"
}

nod_require_tools() {
    if [ "$NOD_DRY" = "1" ]; then
        printf '[dry-run] would check for: git uv node npm systemctl curl runuser (node >= %s)\n' "$NOD_NODE_MIN_MAJOR"
        return 0
    fi
    local tool
    for tool in "$@"; do
        command -v "$tool" >/dev/null 2>&1 || nod_die "$tool is not installed (docs/linux-server.md, step 1)"
    done
    local node_major
    node_major="$(node --version | sed -e 's/^v//' -e 's/\..*//')"
    [ "$node_major" -ge "$NOD_NODE_MIN_MAJOR" ] 2>/dev/null ||
        nod_die "node $NOD_NODE_MIN_MAJOR or newer is needed (found major '$node_major'): install Node LTS from NodeSource"
}

nod_python() {
    printf '%s' "$NOD_ROOT/apps/api/.venv/bin/python"
}

# Git runs as root (it owns the deploy key) over a tree the service user owns.
nod_git_safe_directory() {
    if [ "$NOD_DRY" = "1" ]; then
        nod_run git config --global --add safe.directory "$NOD_ROOT"
        return 0
    fi
    if ! git config --global --get-all safe.directory | grep -qxF "$NOD_ROOT"; then
        git config --global --add safe.directory "$NOD_ROOT"
    fi
}

# The code tree belongs to the service user (npm writes into it); the two files that hold
# credentials do not: the app reads its own file through the group, and nothing but root can read
# the database owner's. Nor do the Python, the uv cache and the environment root runs.
nod_fix_ownership() {
    nod_run chown -R "$NOD_USER:$NOD_USER" "$NOD_ROOT"
    nod_root_owned "$(nod_tools)" "$NOD_ROOT/apps/api/.venv"
    nod_run chown "root:$NOD_USER" "$NOD_ROOT/etc/nod.env"
    nod_run chmod 640 "$NOD_ROOT/etc/nod.env"
    nod_run chown root:root "$NOD_ROOT/etc/migrations.env"
    nod_run chmod 600 "$NOD_ROOT/etc/migrations.env"
    # The Google service-account key, when it is there: readable by the service, not by others.
    if [ -f "$NOD_ROOT/etc/google-service-account.json" ]; then
        nod_run chown "root:$NOD_USER" "$NOD_ROOT/etc/google-service-account.json"
        nod_run chmod 640 "$NOD_ROOT/etc/google-service-account.json"
    fi
}

nod_build() {
    local tools
    tools="$(nod_tools)"
    nod_run install -d -o root -g root -m 755 "$tools" "$tools/python" "$tools/uv-cache"
    nod_as_root_uv uv sync --frozen --no-dev
    nod_as_app env -C "$NOD_ROOT/apps/web" npm ci --ignore-scripts
    nod_as_app env -C "$NOD_ROOT/apps/web" npm run build
}

# Root, not the service user: the owner login in migrations.env is for `migrate` alone. The
# interpreter is the root-owned one in .tools, through the root-owned environment.
nod_migrate() {
    nod_run env -C "$NOD_ROOT" PYTHONDONTWRITEBYTECODE=1 "$(nod_python)" -m nod.cli migrate
}

# Any other command that needs the owner login (backup, restore): root too, the same way.
nod_cli_as_root() {
    nod_run env -C "$NOD_ROOT" PYTHONDONTWRITEBYTECODE=1 "$(nod_python)" -m nod.cli "$@"
}

nod_install_units() {
    local unit
    for unit in "${NOD_UNITS[@]}"; do
        nod_run install -m 644 -o root -g root "$NOD_ROOT/etc/systemd/$unit.service" "$NOD_UNIT_DIR/$unit.service"
    done
    nod_run systemctl daemon-reload
}

nod_wait_health() {
    if [ "$NOD_DRY" = "1" ]; then
        printf '[dry-run] would wait up to 60 s for %s\n' "$NOD_HEALTH_URL"
        return 0
    fi
    local waited=0
    while [ "$waited" -lt 60 ]; do
        if curl -fsS --max-time 5 "$NOD_HEALTH_URL" >/dev/null 2>&1; then
            printf 'API healthy.\n'
            return 0
        fi
        sleep 2
        waited=$((waited + 2))
    done
    nod_die "the API is not healthy after 60 s: journalctl -u nod-api -n 50 --no-pager, and var/logs/api.log"
}

nod_check_active() {
    nod_run systemctl is-active "${NOD_UNITS[@]}"
}
