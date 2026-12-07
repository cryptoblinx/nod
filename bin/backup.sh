#!/usr/bin/env bash
# Back up the outreach schema on a Linux server into var/backups. Run as root.
#
#   sudo /srv/outreach/bin/backup.sh                 # keeps the 14 newest dumps
#   sudo /srv/outreach/bin/backup.sh --keep 30
#   NOD_INSTALL_DRY_RUN=1 /srv/outreach/bin/backup.sh # print every step, change nothing
#
# It needs pg_dump and pg_restore of the server's version or newer (or NOD_PG_BIN set to their
# folder). Root, like migrate: the dump is taken with the owner login, which only root can read.
# Nothing here prints a secret. ASCII only. See docs/linux-server.md.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/deploy.sh
. "$SCRIPT_DIR/../lib/deploy.sh"

main() {
    local keep=14
    local rest=()
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --keep)
                [ "$#" -ge 2 ] || nod_die "--keep needs a number"
                keep="$2"
                shift 2
                ;;
            *)
                rest+=("$1")
                shift
                ;;
        esac
    done
    case "$keep" in
        '' | *[!0-9]* | 0*) nod_die "--keep must be a whole number, 1 or more" ;;
    esac
    nod_parse_args ${rest[@]+"${rest[@]}"}
    nod_require_root_user backup.sh
    nod_require_bootstrap_files
    nod_step "1/2 the folder of the dumps (root's, closed to everybody else)"
    nod_run install -d -o root -g root -m 700 "$NOD_ROOT/var/backups"
    nod_step "2/2 dump the outreach schema and prune older dumps"
    nod_cli_as_root backup --out "$NOD_ROOT/var/backups" --keep "$keep"
}

main "$@"
