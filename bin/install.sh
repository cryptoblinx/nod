#!/usr/bin/env bash
# Install nod on a Linux server. Run as root, from the clone in /srv/outreach. Safe to re-run.
#
#   sudo /srv/outreach/bin/install.sh
#   NOD_INSTALL_DRY_RUN=1 /srv/outreach/bin/install.sh     # print every step, change nothing
#
# It stops at once if `nod bootstrap-db` has not been run (no app settings file in
# etc/): the database and its two logins must exist first. See docs/linux-server.md.
# Nothing here prints a secret. ASCII only.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/deploy.sh
. "$SCRIPT_DIR/../lib/deploy.sh"

create_service_user() {
    nod_step "1/8 system user '$NOD_USER' (no login, no shell)"
    if [ "$NOD_DRY" != "1" ] && id -u "$NOD_USER" >/dev/null 2>&1; then
        printf 'user %s already exists.\n' "$NOD_USER"
        return 0
    fi
    nod_run useradd --system --user-group --home-dir "$NOD_ROOT/var/home" --no-create-home \
        --shell /usr/sbin/nologin "$NOD_USER"
}

create_directories() {
    nod_step "2/8 folders under var/ (the only place the services may write)"
    nod_run install -d -o "$NOD_USER" -g "$NOD_USER" -m 750 \
        "$NOD_ROOT/var" "$NOD_ROOT/var/logs" "$NOD_ROOT/var/home" \
        "$NOD_ROOT/var/cache" "$NOD_ROOT/var/cache/npm" \
        "$NOD_ROOT/var/imports" "$NOD_ROOT/var/exports" "$NOD_ROOT/var/backups" "$NOD_ROOT/var/dryrun-outbox"
}

create_admin_if_missing() {
    nod_step "6/8 dashboard admin account"
    if [ "$NOD_DRY" = "1" ]; then
        printf '[dry-run] would run admin-exists and, if there is no admin, create-admin (interactive)\n'
        return 0
    fi
    local code=0
    nod_as_app "$(nod_python)" -m nod.cli admin-exists || code=$?
    case "$code" in
        0) printf 'admin account already exists.\n' ;;
        3)
            printf 'Choose the dashboard admin password (at least 12 characters):\n'
            nod_as_app "$(nod_python)" -m nod.cli create-admin
            ;;
        *) nod_die "could not check for an admin account" ;;
    esac
}

start_services() {
    nod_step "7/8 systemd units"
    nod_install_units
    nod_run systemctl enable "${NOD_UNITS[@]}"
    nod_run systemctl restart "${NOD_UNITS[@]}"
    nod_wait_health
    nod_check_active
}

publish_panel() {
    nod_step "8/8 panel on 127.0.0.1:8400 (never public)"
    printf 'Reach the panel over a private network or an authenticated proxy, never the public internet.\n'
}

main() {
    nod_parse_args "$@"
    nod_require_root_user install.sh
    nod_require_bootstrap_files
    nod_require_tools git uv node npm systemctl curl runuser
    printf 'Installing nod in %s\n' "$NOD_ROOT"
    create_service_user
    create_directories
    nod_step "3/8 ownership and credential file modes"
    nod_git_safe_directory
    nod_fix_ownership
    nod_step "4/8 python environment (as root, from .tools) and web build"
    nod_build
    nod_step "5/8 database migrations (as root: the owner login is read by migrate alone)"
    nod_migrate
    create_admin_if_missing
    start_services
    publish_panel
    printf '\nInstalled. Next: docs/going-live.md.\n'
}

# One line: bash must not read past it if a pull replaces this file while it runs.
main "$@"; exit $?
