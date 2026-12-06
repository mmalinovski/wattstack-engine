# WattStack Engine — Production Dockerfile
# Lean by default for Railway Free (< 0.5 GB RAM Ops Dashboard).
# Pass `--build-arg INSTALL_PLAYWRIGHT=true` if deploying a full Playwright worker container.
FROM python:3.12-slim

ARG INSTALL_PLAYWRIGHT=false

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    UV_LINK_MODE=copy \
    WATTSTACK_ENV=production \
    PATH="/app/.venv/bin:/root/.local/bin:${PATH}"

WORKDIR /app

# Install uv binary
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

# Copy dependency definitions first for clean Docker layer caching
COPY pyproject.toml uv.lock .python-version README.md ./
COPY src ./src
COPY scripts ./scripts
COPY supabase ./supabase

# Install Python runtime dependencies (and Playwright Chromium only when requested)
RUN uv sync --no-dev \
    && if [ "$INSTALL_PLAYWRIGHT" = "true" ]; then uv run playwright install --with-deps chromium; fi \
    && mkdir -p /app/output/charts

EXPOSE 8000

CMD ["sh", "-c", "uvicorn src.dashboard.app:app --host 0.0.0.0 --port ${PORT:-8000}"]
