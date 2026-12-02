# syntax=docker/dockerfile:1
# Build: dependencies from uv.lock, then the project, into /app/.venv.
FROM ghcr.io/astral-sh/uv:0.13.12@sha256:9a080616fc96583cc7014041433121eec66b0e00d255a25b4d9ba81397716fbb AS uv

FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

# Runtime: no uv, no build tools, non-root user, database in a volume.
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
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
