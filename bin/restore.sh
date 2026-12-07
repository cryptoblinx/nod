#!/usr/bin/env bash
# Restore a dump of the outreach schema into a database that has NO outreach schema. Run as root.
#
#   sudo /srv/outreach/bin/restore.sh <dump> --database <name>
#   NOD_INSTALL_DRY_RUN=1 /srv/outreach/bin/restore.sh <dump> --database <name>
#
# It never writes over an existing outreach schema, and there is no flag to make it: the database
# is named out loud on purpose. Nothing here prints a secret. ASCII only.
# See docs/linux-server.md.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/deploy.sh
. "$SCRIPT_DIR/../lib/deploy.sh"

usage() {
    nod_die "usage: restore.sh <dump> --database <name> [--root DIR]"
}

main() {
    local dump="" database=""
    local rest=()
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --database)
                [ "$#" -ge 2 ] || usage
                database="$2"
                shift 2
                ;;
            --root)
                [ "$#" -ge 2 ] || usage
                rest+=("$1" "$2")
                shift 2
                ;;
            -h | --help)
                rest+=("$1")
                shift
                ;;
            -*)
                usage
                ;;
            *)
                [ -z "$dump" ] || usage
                dump="$1"
                shift
                ;;
        esac
    done
    nod_parse_args ${rest[@]+"${rest[@]}"}
    [ -n "$dump" ] || usage
    [ -n "$database" ] || usage
    # The command below runs from the install folder: a relative path would be read from there.
    case "$dump" in
        /*) ;;
        *) dump="$PWD/$dump" ;;
    esac
    nod_require_root_user restore.sh
    nod_require_bootstrap_files
    nod_step "1/1 restore into database $database (refused if it already has an outreach schema)"
    nod_cli_as_root restore "$dump" --database "$database"
}

main "$@"
