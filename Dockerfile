# syntax=docker/dockerfile:1
# Build: dependencies from uv.lock, then the project, into /app/.venv.
FROM ghcr.io/astral-sh/uv:0.13.10@sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f AS uv

FROM python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

# Runtime: no uv, no build tools, non-root user, database in a volume.
FROM python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e
RUN useradd --system --uid 10001 --home-dir /nonexistent --shell /usr/sbin/nologin app \
    && mkdir /data && chown app /data
COPY --from=build --chown=root:root /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    DOMAIN_OPS_DB_PATH=/data/domain_ops.db \
    DOMAIN_OPS_HTTP_HOST=0.0.0.0 \
    DOMAIN_OPS_HTTP_PORT=8000
USER app
VOLUME ["/data"]
EXPOSE 8000
# The seed is idempotent (INSERT OR IGNORE). Secrets come from the environment at start, never the image.
CMD ["sh", "-c", "domain-ops db init --seed && exec domain-ops serve --http"]
