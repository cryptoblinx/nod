#!/usr/bin/env bash
# Update nod on a Linux server: pull, rebuild, migrate, restart. Run as root.
#
#   sudo /srv/outreach/bin/update.sh
#   NOD_INSTALL_DRY_RUN=1 /srv/outreach/bin/update.sh     # print every step, change nothing
#
# Nothing here prints a secret. ASCII only.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/deploy.sh
. "$SCRIPT_DIR/../lib/deploy.sh"

main() {
    nod_parse_args "$@"
    nod_require_root_user update.sh
    nod_require_bootstrap_files
    nod_require_tools git uv node npm systemctl curl runuser
    nod_step "1/6 pull (fast-forward only)"
    nod_git_safe_directory
    nod_run git -C "$NOD_ROOT" pull --ff-only
    nod_step "2/6 ownership and credential file modes"
    nod_fix_ownership
    nod_step "3/6 python environment (as root, from .tools) and web build"
    nod_build
    nod_step "4/6 database migrations"
    nod_migrate
    nod_step "5/6 systemd units and restart"
    nod_install_units
    nod_run systemctl restart "${NOD_UNITS[@]}"
    nod_step "6/6 check"
    nod_wait_health
    nod_check_active
    if [ "$NOD_DRY" = "1" ]; then
        printf '[dry-run] would print the commit now deployed\n'
    else
        printf 'Updated to %s.\n' "$(git -C "$NOD_ROOT" rev-parse --short HEAD)"
    fi
}

# One line: bash must not read past it if a pull replaces this file while it runs.
main "$@"; exit $?
