FROM node:24-bookworm-slim AS frontend
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

FROM python:3.12-slim AS dependencies
COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --no-python-downloads

FROM python:3.12-slim
WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DATABASE_URL=sqlite+aiosqlite:////data/alliance.sqlite
# Official Debian installation method, with a pinned CLI version.
RUN apt-get update \
    && apt-get install -y --no-install-recommends bash curl ca-certificates \
    && curl -1sLf 'https://artifacts-cli.infisical.com/setup.deb.sh' -o /tmp/infisical-setup.sh \
    && bash /tmp/infisical-setup.sh \
    && apt-get update \
    && apt-get install -y --no-install-recommends infisical=0.46.4 \
    && rm /tmp/infisical-setup.sh \
    && rm -rf /var/lib/apt/lists/*
RUN useradd --uid 10001 --user-group --no-create-home alliance \
    && install -d -m 700 -o alliance -g alliance /data
COPY --from=dependencies /app/.venv ./.venv
COPY --from=frontend /web/dist ./web/dist
COPY alembic.ini ./
COPY migrations/ ./migrations/
COPY alliance/ ./alliance/
COPY --chmod=755 docker/with-infisical /usr/local/bin/with-infisical
USER alliance
EXPOSE 8000
ENTRYPOINT ["with-infisical"]
CMD ["sh", "-c", "umask 077 && alembic upgrade head && exec python -m uvicorn alliance.api:create_app --factory --host 0.0.0.0 --port 8000 --workers 1 --no-access-log"]
