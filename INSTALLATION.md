# Installation Guide

This guide describes how to install the Music Tools API with Docker. Docker is the only supported installation. To run the code on your computer for development, see [CONTRIBUTING.md](CONTRIBUTING.md). For the API endpoints, see [API_DOCUMENTATION.md](API_DOCUMENTATION.md). For a production server, see [DEPLOYMENT.md](DEPLOYMENT.md).

## Prerequisites

### Resources

The resource values below are estimates. The real needs depend on the audio length and the Demucs model.

- **Operating system**: Linux, macOS, or Windows with Docker
- **CPU**: 2 cores or more
- **RAM**: 4 GB or more. Stem separation needs more memory.
- **Disk space**: Enough space for the Docker image and the Demucs models
- **Network**: Internet access to download packages and models

### Software

- **Docker** with Docker Compose. The image includes Python and FFmpeg. Compose also starts Redis, which stores the rate limit counters. Without Redis, the rate limiter uses memory, and `/health` returns the status `degraded`.

## Install with Docker

### 1. Install Docker

- **Windows and macOS**: Install Docker Desktop from https://www.docker.com.
- **Linux**: Follow the Docker installation guide for your distribution.

### 2. Clone the repository and start the service

```bash
git clone https://github.com/AdarBahar/music-tools-API.git
cd music-tools-API
cp .env.example .env   # set VALID_API_KEYS in this file
mkdir -p data/uploads data/outputs data/logs
docker compose up -d --build
```

The `.env` file must exist before you start the service. Compose mounts it into the container. The `data/` folders store the uploads, the outputs, and the logs.

### 3. Check the service

```bash
curl http://localhost:8001/health
```

The API runs on host port 8001. Compose maps this port to port 8000 in the container. To use another host port, change the `ports` value in `docker-compose.yml`.

The Swagger UI at `http://localhost:8001/docs` is available only when `DEBUG=true`. The Compose file sets `DEBUG=false`. The file [openapi.json](openapi.json) has the same schema.

## Production setup

For a production server, use the steps in [DEPLOYMENT.md](DEPLOYMENT.md). The main steps are:

- Use the Docker Compose setup. Start the Nginx service with `docker compose --profile production up -d`.
- Set `DEBUG=false`.
- Set `REQUIRE_API_KEY=true` and provide `VALID_API_KEYS`.

## Configuration

Set the values in `.env`. The file `.env.example` lists all settings with comments. These are the most common settings:

```bash
# Server
API_HOST=0.0.0.0
API_PORT=8000
DEBUG=false

# Files
MAX_FILE_SIZE_MB=100
CLEANUP_INTERVAL_HOURS=24
FILE_RETENTION_HOURS=48

# Audio processing
DEFAULT_AUDIO_QUALITY=0
DEFAULT_AUDIO_FORMAT=mp3
DEFAULT_DEMUCS_MODEL=htdemucs
DEFAULT_STEM_FORMAT=mp3

# Redis (rate limit counters)
REDIS_URL=redis://localhost:6379/0   # Compose replaces this value

# API keys
REQUIRE_API_KEY=true
VALID_API_KEYS=key1,key2
```

Inside Docker, Compose sets `REDIS_URL` to `redis://redis:6379/0`. Keep that value for Docker.

### Busy servers

- `MAX_CONCURRENT_OPERATIONS` is the number of stem separations at the same time in each API process. Make sure that the server has enough memory before you increase it.
- Set `MAX_FILE_SIZE_MB` to a higher value only when the server has enough disk space.
- Lower `FILE_RETENTION_HOURS` to free disk space sooner.

### GPU support

Demucs uses CUDA only when the installed PyTorch build supports CUDA and a GPU is visible to the process. The application does not set a device. Check the support with this command:

```bash
docker compose exec music-tools-api python -c "import torch; print(torch.cuda.is_available())"
```

If the result is `False` and you have an NVIDIA GPU, set `TORCH_VARIANT=gpu` in `.env` and build the image again. The container also needs access to the GPU.

## Verification

### Check the service

```bash
# Health
curl http://localhost:8001/health

# Swagger UI (only when DEBUG=true)
curl http://localhost:8001/docs

# YouTube info (GET endpoint)
curl -H "X-API-Key: $MUSIC_TOOLS_API_KEY" "http://localhost:8001/api/v1/youtube-info?url=https://www.youtube.com/watch?v=dQw4w9WgXcQ"
```

## Troubleshooting

### Redis connection error

```bash
docker compose exec redis redis-cli ping
```

The response is `PONG` when Redis runs. If it does not run, start it with `docker compose up -d redis`.

If Redis is not needed for your test, set `ENABLE_RATE_LIMITING=false`. The `/health` check does not report Redis then.

### Port already in use

```bash
lsof -i :8001
```

Stop the process that uses the port, or change the host port in the `ports` value of `docker-compose.yml`.

## Getting help

- Read the [README](README.md) for an overview.
- Read [API_DOCUMENTATION.md](API_DOCUMENTATION.md) for endpoint details.
- Open an issue on GitHub for a specific problem.
- Read the container logs (`docker compose logs music-tools-api`).

## Monitoring

- `/health` returns the status of each check. The check details appear only for callers with a valid API key, or when API keys are off.
- `/api/v1/stats` returns the storage use and the file counts.
- `/metrics` returns Prometheus metrics. It includes request counts, request durations, memory use, and processing times. It needs a valid API key when `REQUIRE_API_KEY=true`.

### Logs

The application writes logs to standard output. It does not write a log file. Use `docker compose logs -f music-tools-api`.
