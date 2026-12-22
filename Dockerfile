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

FROM python:3.12-slim AS runtime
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

# Only the opt-in target downloads the CLI. Both published architectures are pinned.
FROM python:3.12-slim AS infisical-cli
ARG TARGETARCH
RUN TARGETARCH="$TARGETARCH" python - <<'PY'
import hashlib
import io
import os
from pathlib import Path
import tarfile
import urllib.request

checksums = {
    "amd64": "552379d791af8b1ee1857caeaaddca2ec562ca0b1e20590608b7fdbbf9cca269",
    "arm64": "f3462b46d1d3025bbdcdf55a25a7f00b6b3b06962d08c456739919d490b9514a",
}
arch = os.environ["TARGETARCH"]
expected = checksums[arch]
url = f"https://github.com/Infisical/cli/releases/download/v0.46.4/cli_0.46.4_linux_{arch}.tar.gz"
with urllib.request.urlopen(url, timeout=120) as response:
    archive = response.read()
if hashlib.sha256(archive).hexdigest() != expected:
    raise SystemExit("Infisical archive checksum mismatch")
with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
    binary = tar.extractfile("infisical")
    if binary is None:
        raise SystemExit("Infisical binary missing")
    Path("/infisical").write_bytes(binary.read())
Path("/infisical").chmod(0o755)
PY

FROM runtime AS infisical
COPY --from=infisical-cli /infisical /usr/local/bin/infisical
COPY --chmod=755 docker/with-infisical /usr/local/bin/with-infisical
ENTRYPOINT ["with-infisical"]
# Setting ENTRYPOINT clears an inherited CMD, so repeat the original startup.
CMD ["sh", "-c", "umask 077 && alembic upgrade head && exec python -m uvicorn alliance.api:create_app --factory --host 0.0.0.0 --port 8000 --workers 1 --no-access-log"]

# Keep ordinary builds and the existing GHCR publication on the original image.
FROM runtime AS default
