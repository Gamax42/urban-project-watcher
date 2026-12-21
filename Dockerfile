# syntax=docker/dockerfile:1

# ---- build: install the locked dependencies and the package into a virtualenv
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.9.26 /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /src
# Dependencies first, so that a code change does not reinstall them.
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --frozen --no-dev --no-install-project
COPY upw ./upw
RUN uv sync --frozen --no-dev --no-editable

# ---- runtime
FROM python:3.12-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends gosu tzdata \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /opt/venv /opt/venv
COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod 0755 /entrypoint.sh

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UPW_CONFIG_DIR=/config \
    PUID=1000 \
    PGID=1000 \
    UMASK=022 \
    TZ=Europe/Brussels

VOLUME /config
EXPOSE 8785
HEALTHCHECK --interval=60s --timeout=10s --start-period=30s --retries=3 \
    CMD ["python", "-m", "upw.healthcheck"]
ENTRYPOINT ["/entrypoint.sh"]
CMD ["python", "-m", "upw"]
