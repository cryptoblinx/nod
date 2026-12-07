# Running nod on a Linux server

This is the path without Docker: two systemd services (`nod-api`, `nod-worker`) under their own user, with the scripts in `bin/`. It assumes you administer the server and its PostgreSQL. The scripts expect the clone at `/srv/outreach` and a service user named `outreach`; both names are in `lib/deploy.sh`.

Every script takes `NOD_INSTALL_DRY_RUN=1` to print its steps and change nothing.

## 1. Requirements

- PostgreSQL 17, reachable from the server, and its `postgres` superuser password for the one bootstrap step.
- `git`, `uv`, Node.js 22 with `npm`, `curl`, systemd.
- `pg_dump` and `pg_restore` of the server's version or newer, for backups.

## 2. Clone and create the database

```
sudo git clone https://github.com/cryptoblinx/nod.git /srv/outreach
cd /srv/outreach/apps/api
sudo -u postgres createdb nod
sudo uv sync --frozen --no-dev
sudo uv run nod bootstrap-db
```

`bootstrap-db` asks for the `postgres` password, creates the schema `outreach` with two roles inside the database `nod`, and writes two files:

- `etc/nod.env`: the application login (`outreach_app`), read by the services.
- `etc/migrations.env`: the schema owner's login (`outreach_owner`), read by root for `migrate`, `backup` and `restore`.

It refuses to overwrite either file. Add your own settings to `etc/nod.env` below the login; `etc/nod.env.example` shows them and [configuration.md](configuration.md) explains them.

## 3. Install

```
sudo /srv/outreach/bin/install.sh
```

It creates the service user and the folders under `var/`, sets the file modes of the two settings files, builds the Python environment and the panel, applies the migrations, asks for the admin password, and starts the two services. It is safe to run again.

The panel listens on `127.0.0.1:8400`. Reach it through an SSH tunnel, a private network or an authenticated proxy. Never publish it.

## 4. Update

```
sudo /srv/outreach/bin/update.sh
```

Pull, rebuild, migrate, restart.

## 5. Backup and restore

```
sudo /srv/outreach/bin/backup.sh              # keeps the 14 newest dumps in var/backups
sudo /srv/outreach/bin/backup.sh --keep 30
sudo /srv/outreach/bin/restore.sh <dump> --database <name>
```

`restore.sh` writes only into a database that has no `outreach` schema. To restore over an install, move the old schema out of the way yourself first. Copy the dumps off the server: they hold your leads and your mail.

With Docker, back up with `docker compose exec -T db pg_dump -U nod -n outreach -Fc nod > nod.dump` and restore into an empty database with `docker compose exec -T db pg_restore -U nod -d nod < nod.dump`. The `-T` matters: without it the dump is corrupted.

## 6. The public unsubscribe host

See [going-live.md](going-live.md), step 4. `etc/caddy/Caddyfile.example` is the Caddy configuration: only `/u/*` reaches nod, everything else is a 404, and there is no access log because the unsubscribe token is part of the path. Open ports 80 and 443 for Caddy and nothing else.

## Logs

JSON, one file per process, under `var/logs`. They carry ids, never mail text, addresses or secrets.
