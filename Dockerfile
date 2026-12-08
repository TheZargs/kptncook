# Build kptncook from the repository source (not from PyPI), so the image
# always matches the checked-out commit.

FROM python:3.14-slim AS builder

RUN pip install --no-cache-dir "uv>=0.11,<0.12"

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0

WORKDIR /app

# Install dependencies first so this layer is cached between source changes.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
RUN uv sync --frozen --no-dev --no-editable


FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    KPTNCOOK_HOME=/data \
    PATH=/app/.venv/bin:$PATH

COPY --from=builder /app/.venv /app/.venv
# Daily scheduler for long-running deployments (see compose.yaml).
COPY docker/scheduler.py /app/scheduler.py

VOLUME ["/data"]

ENTRYPOINT ["kptncook"]
