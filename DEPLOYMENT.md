# Music Tools API - Deployment Guide

## Quick Start

### Prerequisites
- Docker and Docker Compose installed
- At least 4GB RAM (8GB+ recommended)
- FFmpeg (included in Docker image)

### 1. Clone and Setup
```bash
cd music-tools-API
cp .env.example .env
# Set VALID_API_KEYS in .env. Edit the other values if necessary.
```

### 2. Start the Service
```bash
./scripts/start.sh
```

### 3. Access the API
The Compose file maps the API to host port 8001.
- API: http://localhost:8001
- Documentation: http://localhost:8001/docs (only when `DEBUG=true`)
- Health Check: http://localhost:8001/health

## Manual Installation

### Prerequisites
- Python 3.12 or later
- uv 0.13.7 or later (https://docs.astral.sh/uv)
- FFmpeg
- Redis (optional; stores the rate limit counters)

### 1. Install Dependencies
```bash
uv sync --frozen --extra audio --extra cpu
source .venv/bin/activate
```

### 2. Configure Environment
```bash
cp .env.example .env
# Set VALID_API_KEYS in .env. Edit the other values if necessary.
```

### 3. Start Redis
```bash
redis-server
```

### 4. Start the API
```bash
uvicorn main:app --host 0.0.0.0 --port 8000
```

## Production Deployment

### Docker Compose with Nginx
```bash
# Start with production profile
docker-compose --profile production up -d

# Or customize nginx.conf and start
docker-compose up -d
```

### Environment Variables
Key production settings in `.env`:
```bash
DEBUG=false
API_HOST=0.0.0.0
API_PORT=8000
MAX_FILE_SIZE_MB=100
CLEANUP_INTERVAL_HOURS=24
FILE_RETENTION_HOURS=48
REQUIRE_API_KEY=true
VALID_API_KEYS=your-secret-key-1,your-secret-key-2
```

### SSL/HTTPS Setup
Nginx does not start without a certificate. Do these steps before you start the production profile.
1. Obtain SSL certificates
2. Put them in `ssl/cert.pem` and `ssl/key.pem`. Do not commit the key.
3. Remove the `#` before the `./ssl` volume of the `nginx` service in `docker-compose.yml`

### Monitoring
- Health endpoint: `/health`
- Storage stats: `/api/v1/stats`
- Docker logs: `docker-compose logs -f`

## Performance Tuning

### Hardware Recommendations
- **CPU**: 4+ cores (8+ for heavy usage)
- **RAM**: 8GB minimum, 16GB+ recommended
- **Storage**: SSD for better I/O performance
- **GPU**: Optional. The Docker setup does not request a GPU, so Demucs runs on the CPU in the container. Demucs uses CUDA only when the installed PyTorch build supports it and a GPU is visible to the process.

### Docker Resource Limits
Adjust in `docker-compose.yml`:
```yaml
deploy:
  resources:
    limits:
      memory: 8G
      cpus: '4.0'
```

### Docker image
- The image installs the versions of `uv.lock`. The default is the CPU build of torch. Set `TORCH_VARIANT=gpu` in `.env` and build again for the CUDA build. The container also needs access to the GPU.
- The volume `model_cache` keeps the Demucs models. The volume `temp_data` has the temporary files of Demucs.

### File Cleanup
- Automatic cleanup runs every 24 hours (configurable)
- Manual cleanup: `curl -H "X-API-Key: $MUSIC_TOOLS_API_KEY" -X POST http://localhost:8001/api/v1/cleanup` (Docker port; use 8000 for a manual run)
- Files older than 48 hours are removed (configurable)

## Scaling

### Horizontal Scaling
- Run multiple API instances behind a load balancer
- Share Redis instance between instances
- Use shared storage for uploads/outputs

### Background Processing
- `POST /api/v1/jobs/separate-stems` puts a separation into a queue in the memory of the API process. A stop of the process loses the jobs. The other downloads and separations run while the client waits.
- Only the API processes of one server or one container can share the outputs. Two containers have different host names, also on one machine, and each one shows the running jobs of the other as failed.
- Redis stores the rate limit counters. Share one Redis instance between API instances so that the limits apply to all of them.

## Security

### API Key Authentication
```bash
REQUIRE_API_KEY=true
VALID_API_KEYS=key1,key2,key3
```

Use in requests:
```bash
curl -X POST -H "X-API-Key: your-key" -H "Content-Type: application/json" -d '{"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"}' http://localhost:8001/api/v1/youtube-to-mp3
```

### Rate Limiting
Configure in `nginx.conf`:
```nginx
limit_req_zone $binary_remote_addr zone=api:10m rate=10r/m;
```

### File Upload Security
- File size limits enforced
- File type validation
- Temporary file cleanup

## Troubleshooting

### Common Issues

1. **Out of Memory**
   - Increase Docker memory limits
   - Reduce concurrent operations
   - Enable swap if needed

2. **Slow Stem Separation**
   - Use GPU acceleration
   - Reduce audio file size
   - Use faster Demucs models

3. **Disk Space Issues**
   - Reduce file retention time
   - Increase cleanup frequency
   - Monitor storage usage

### Logs
```bash
# Docker logs
docker-compose logs -f music-tools-api

# Security events are logged to standard output with the "SECURITY" level tag.
# The application does not write an app.log file.
docker-compose logs -f music-tools-api
```

### Health Checks
```bash
# API health (Docker port 8001; use 8000 for a manual run)
curl http://localhost:8001/health

# Storage stats
curl -H "X-API-Key: $MUSIC_TOOLS_API_KEY" http://localhost:8001/api/v1/stats

# Container status
docker-compose ps
```

## Backup and Recovery

### Data Backup
```bash
# Backup data directory
tar -czf backup-$(date +%Y%m%d).tar.gz data/

# Backup configuration
cp .env .env.backup
```

### Recovery
```bash
# Restore data
tar -xzf backup-YYYYMMDD.tar.gz

# Restart services
docker-compose restart
```

## Updates

### Update API Service
```bash
# Pull latest changes
git pull

# Rebuild and restart
docker-compose up -d --build
```

### Update Dependencies
```bash
# Update the versions in uv.lock, then run the tests
uv lock --upgrade

# Rebuild the Docker image
docker compose build
```
