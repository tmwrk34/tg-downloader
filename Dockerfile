# Use official Python 3.13 slim image
FROM python:3.13-slim-bookworm

# Install system dependencies including ffmpeg for media transcoding and nodejs for yt-dlp JS runtime
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    ca-certificates \
    curl \
    nodejs \
    && rm -rf /var/lib/apt/lists/*

# Install uv from official binary
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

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
COPY pyproject.toml uv.lock ./

# Install project dependencies into virtual environment
RUN uv sync --frozen --no-dev

# Copy the application source code
COPY . .

# Create non-root user and data directories for runtime security
RUN useradd -m -u 1000 appuser && \
    mkdir -p /app/downloads /app/data/mem0 /app/data/qdrant && \
    chown -R appuser:appuser /app

USER appuser

# Run bot
CMD ["python", "bot.py"]

