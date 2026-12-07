# syntax=docker/dockerfile:1
# One image for the API (which also serves the panel) and the worker.

FROM node:22-slim AS web
WORKDIR /build/apps/web
COPY apps/web/package.json apps/web/package-lock.json ./
RUN npm ci
COPY apps/web/ ./
RUN npm run build

FROM python:3.13-slim AS api
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app/apps/api
COPY apps/api/pyproject.toml apps/api/uv.lock apps/api/.python-version ./
RUN uv sync --frozen --no-dev --no-install-project
COPY apps/api/alembic.ini ./
COPY apps/api/migrations ./migrations
COPY apps/api/src ./src
RUN uv sync --frozen --no-dev

FROM python:3.13-slim
RUN useradd --system --uid 10001 --user-group --home-dir /app/var/home --no-create-home \
        --shell /usr/sbin/nologin nod \
    && install -d -o nod -g nod /app/var
WORKDIR /app
COPY --from=api /app/apps/api /app/apps/api
COPY --from=web /build/apps/web/dist /app/apps/web/dist
COPY etc/cold-guide-en.md etc/humanizer-email-en.md /app/etc/
COPY LICENSE /app/LICENSE
COPY bin/docker-entrypoint.sh /usr/local/bin/nod-entrypoint
RUN chmod 755 /usr/local/bin/nod-entrypoint
# NOD_CONTAINER=1 is what lets the server listen on every interface: publish the port on the
# host's loopback address only (the compose file does).
ENV PATH="/app/apps/api/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/app/var/home \
    NOD_CONTAINER=1 \
    NOD_BIND_HOST=0.0.0.0
USER nod
VOLUME /app/var
EXPOSE 8400
ENTRYPOINT ["nod-entrypoint"]
CMD ["serve"]
