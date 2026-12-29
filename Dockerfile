# Music Tools API Service Dockerfile

FROM ghcr.io/astral-sh/uv:0.14.0 AS uv

# Build stage: install the versions of uv.lock into /opt/venv
FROM python:3.12-slim AS build

COPY --from=uv /uv /usr/local/bin/uv

# diffq (for the mdx_extra_q model) has no wheel for Python 3.12, so it needs a compiler.
RUN apt-get update && apt-get install -y --no-install-recommends gcc g++ libc6-dev \
    && rm -rf /var/lib/apt/lists/*

ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_NO_CACHE=1

WORKDIR /app
COPY pyproject.toml uv.lock ./

# The torch build: cpu, or gpu for the CUDA build.
ARG TORCH_VARIANT=cpu
RUN uv sync --frozen --no-install-project --extra audio --extra "$TORCH_VARIANT"


# Build stage: the stem player of the web page, from a fixed commit
FROM node:22-alpine AS player

ARG STEM_PLAYER_COMMIT=6d5a7123919c956e56e58c4e4d1793c54820e4ac
ADD https://github.com/AdarBahar/sync-stem-player.git#${STEM_PLAYER_COMMIT} /src
WORKDIR /src
RUN npm ci --no-audit --no-fund && npm run build


FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Create non-root user
RUN useradd --create-home --shell /bin/bash app

COPY --from=build /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Copy application code
COPY . .
COPY --from=player /src/dist ./app/ui/player

# The directories that the service writes to. A new named volume gets the same owner.
RUN mkdir -p uploads outputs temp logs /home/app/.cache && \
    chown app:app uploads outputs temp logs /home/app/.cache

# Switch to non-root user
USER app

# Expose port
EXPOSE 8000

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
    CMD curl -f http://localhost:8000/health || exit 1

# Run the application
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
