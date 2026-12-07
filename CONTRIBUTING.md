# Contributing

Bug reports and pull requests are welcome. For a change in behavior, open an issue first so the approach can be agreed before you write it.

## Layout

```
apps/api    Python 3.13: FastAPI, SQLAlchemy, Alembic. The API, the worker and the CLI.
apps/web    React, Vite, TypeScript. The panel.
bin, lib    Shell scripts for the Linux server install.
etc         The settings template, the writing guides, systemd units, the Caddy example.
docs        Guides.
```

## Development setup

You need Python 3.13 with [uv](https://docs.astral.sh/uv/), Node.js 22 and a PostgreSQL 17 you can create databases in. The quickest is a throwaway container:

```
docker run -d --name nod-dev-pg -e POSTGRES_PASSWORD=postgres -p 55432:5432 postgres:17
docker exec nod-dev-pg psql -U postgres -c "CREATE DATABASE nod_dev"
```

Run the app against it:

```
cp etc/nod.env.example etc/nod.env
export NOD_DATABASE_URL=postgresql+psycopg://postgres:postgres@127.0.0.1:55432/nod_dev

cd apps/web && npm ci && npm run build && cd ../api
uv sync
uv run nod migrate
uv run nod create-admin
uv run nod demo
uv run nod serve        # the panel on http://127.0.0.1:8400
uv run nod worker       # in a second terminal
```

For work on the panel, `npm run dev` in `apps/web` serves it on port 5173 and proxies `/api` to the running API.

## Tests

The API tests create and drop their own schema in a database named by two variables. Use a database that holds nothing else, and run one test session at a time against it.

```
docker exec nod-dev-pg psql -U postgres -c "CREATE DATABASE nod_test"
export NOD_TEST_ADMIN_URL=postgresql://postgres:postgres@127.0.0.1:55432/postgres
export NOD_TEST_DATABASE_URL=postgresql+psycopg://postgres:postgres@127.0.0.1:55432/nod_test

cd apps/api
uv run pytest --tb=short
uv run ruff check .
uv run ruff format --check .
```

Use `--tb=short`: a long traceback of a failing database test can print the connection string.

The panel:

```
cd apps/web
npm test
npm run lint
npm run build
```

The end-to-end journey (Playwright) needs its own database, migrated, with an admin and the seed in `apps/web/e2e/seed-leads.sql`. `.github/workflows/e2e.yml` is the exact recipe.

## What a change must keep

These rules are the product. A pull request that weakens one will not be merged.

- No email leaves without an approval bound to its exact content, by a person or by an autonomy level the owner turned on.
- The per-mailbox daily cap, the mailbox modes and the gate (G1 to G6) hold on every path that sends.
- A suppressed address or domain is never written to. An opt-out is honored before the next send.
- Anything uncertain after the message was handed to the mail server is recorded as uncertain and never sent again by itself.
- Nothing that identifies a person (mail text, addresses) and no secret goes to a log, an error message or an audit detail.
- There is one worker process.

Write the test first, keep functions small, and match the style around you. Database changes go in a new Alembic revision; `test_models_match_migrations` and `test_schema_english.py` must stay green.

## Commits and pull requests

Use short conventional commit subjects (`feat:`, `fix:`, `docs:`, `test:`, `chore:`). Say in the pull request what changed, why, and how you tested it.

By contributing you agree that your contribution is licensed under AGPL-3.0-or-later.
