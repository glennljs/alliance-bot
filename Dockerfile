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
RUN useradd --uid 10001 --user-group --no-create-home alliance \
    && install -d -m 700 -o alliance -g alliance /data
COPY --from=dependencies /app/.venv ./.venv
COPY --from=frontend /web/dist ./web/dist
COPY alembic.ini ./
COPY migrations/ ./migrations/
COPY alliance/ ./alliance/
USER alliance
EXPOSE 8000
CMD ["sh", "-c", "umask 077 && alembic upgrade head && exec python -m uvicorn alliance.api:create_app --factory --host 0.0.0.0 --port 8000 --workers 1 --no-access-log"]
