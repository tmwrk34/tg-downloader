# syntax=docker/dockerfile:1
# Use official Python 3.13 slim image
FROM python:3.13-slim-bookworm

# Install system dependencies including ffmpeg for media transcoding, nodejs for yt-dlp JS runtime, and tzdata for chat timezones
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    ca-certificates \
    curl \
    nodejs \
    tzdata \
    && rm -rf /var/lib/apt/lists/*

# Install pinned uv release from official binary
COPY --from=ghcr.io/astral-sh/uv:0.6 /uv /uvx /bin/

# Create non-root user and runtime directories early so they stay cached
RUN useradd -m -u 1000 appuser && \
    mkdir -p /app/downloads /app/data/mem0 /app/data/qdrant && \
    chown -R appuser:appuser /app

# Set working directory
WORKDIR /app

# Enable bytecode compilation and optimize Python
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    MEM0_DIR=/app/data/mem0 \
    MEM0_TELEMETRY=false \
    PATH="/app/.venv/bin:$PATH"

# Copy dependency specifications first to leverage Docker layer caching
COPY --chown=appuser:appuser pyproject.toml uv.lock ./

# Install project dependencies into virtual environment with persistent BuildKit uv cache
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev

# Copy the application source code (no slow recursive chown over .venv!)
COPY --chown=appuser:appuser . .

USER appuser

# Run bot
CMD ["python", "bot.py"]

