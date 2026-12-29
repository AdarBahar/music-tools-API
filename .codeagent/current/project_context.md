# Project Context

## Project paths and deployment context

**Repository**: `/Users/adar/Code/music-tools-API/`  
**Main Application**: `main.py` (FastAPI application)  
**API Base URL**: `http://localhost:8001` (Docker), `http://localhost:8000` (Direct)  
**Docker Service**: `music-tools-API` (port 8001:8000)  
**Dependencies**: Redis (container port 6379, host port 6380), Docker/Docker Compose  
**Data Volumes**: `./data/uploads`, `./data/outputs`, `./data/logs`  
**Environment**: `.env` file (mounted read-only in Docker)  
**Package Management**: `pyproject.toml`, `uv.lock`  

## System Overview

Music Tools API is a standalone REST API service for audio processing that provides:

1. **YouTube to MP3 Conversion**: Convert YouTube videos to high-quality audio files with configurable quality and format options
2. **AI-Powered Audio Stem Separation**: Separate audio into vocals, drums, bass, and other instruments using Meta's Demucs models

## Current Architecture

- **Framework**: FastAPI with async support
- **Background Tasks**: Worker threads and a queue in the API process. Demucs runs in a subprocess that stays alive between jobs.
- **AI Models**: Demucs (htdemucs, htdemucs_ft, mdx_extra, mdx_extra_q)
- **File Processing**: yt-dlp for YouTube downloads, Demucs for stem separation
- **Containerization**: Docker with docker-compose orchestration
- **File Management**: Automatic cleanup scheduler, configurable retention

## Key Features

- Clean filename generation using video titles (no random IDs)
- Smart stem naming preserving original filenames with suffixes
- GPU use depends on the PyTorch build and the host. The code sets no device.
- Multiple audio formats (mp3, m4a, wav, flac, aac, opus)
- A queue for separations, with progress (`/api/v1/jobs/...`). For the other routes, the request waits until the job ends.
- Configurable quality settings (0-10 scale)
- Professional-grade output suitable for remixing

## Recent Status

- Docker is the only supported installation.
- `openapi.json` has the API schema. A test compares it with the code.
- `CHANGELOG.md` lists the changes. `known_issues.md` lists the open problems.
