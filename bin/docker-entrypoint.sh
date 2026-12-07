#!/bin/sh
# Entry point of the container image: `serve` applies the database migrations first, every other
# command (worker, demo, create-admin, run-job ...) goes straight to the nod CLI.
# Nothing here prints a secret. ASCII only.
set -eu

mkdir -p /app/var/home /app/var/logs

if [ "${1:-serve}" = "serve" ]; then
    nod migrate
fi

exec nod "$@"
