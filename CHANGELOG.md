# Changelog

All notable changes to the Music Tools API project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Removed
- **BREAKING**: `requirements.txt`, `requirements-core.txt`, `requirements-audio.txt` and `setup.py`. `pyproject.toml` has the dependencies and `uv.lock` has the exact versions. Install with `uv sync --frozen --extra audio --extra cpu`.
- The setting `FILE_UPLOAD_TIMEOUT`. It had no effect.
- The dependency `librosa`. The API did not use it.
- **BREAKING**: The installation without Docker: `quick-start.sh`, `scripts/deploy.sh`, `scripts/build_dist.sh`, the systemd steps and the guide for a Hetzner server. Use Docker Compose. The setup for development does not change, see `CONTRIBUTING.md`. If you have an old `music-tools-api-dist.zip`, delete it. It can contain `.env` with your API keys.
- The API does not copy the variables of `.env` into its process environment. The settings of the API still come from `.env`. Set a variable for yt-dlp, Demucs or a proxy (for example `HTTPS_PROXY`) in the environment of the service.

### Security
- **BREAKING**: `.env.example` has `REQUIRE_API_KEY=true` and no keys. A new installation refuses requests until you set `VALID_API_KEYS`. An existing `.env` file does not change.
- The API writes a warning to the log at startup when the API key checks are off and `API_HOST` is not a loopback address, and when the checks are on without a key.
- **BREAKING**: If `DEMUCS_MODELS_ALLOWLIST` has only unknown names, no model is permitted. Before, all models were permitted.
- **BREAKING**: Docker Compose publishes the API (8001) and Redis (6380) on `127.0.0.1` only. Set `API_BIND_ADDRESS` in `.env` to publish the API on a different address.
- **BREAKING**: Nginx no longer serves the output directory at `/downloads/`. That path did not check the API key. Use the `/api/v1/download/` routes.
- The API checks the key, the rate limit and the body size before it reads the request body. A body that is too large returns 413. A rejected request with a valid key also counts for the rate limit.
- **BREAKING**: A YouTube URL must point to one video. Playlist, channel and search pages return 400.
- **BREAKING**: A stream that is live now, a video longer than `MAX_VIDEO_DURATION_MINUTES` (default 180) or a download larger than `MAX_DOWNLOAD_SIZE_MB` (default 500) returns 422.
- **BREAKING**: `GET /api/v1/youtube-info` has a limit of 20 requests per minute. Each item in `audio_formats` has seven fields. It no longer has the media URL and the request headers.
- The errors of the YouTube, stem, `/api/v1/cleanup`, `/api/v1/stats` and `/metrics` routes no longer contain exception text with server paths.

### Fixed
- The web page: "Change API key" stops the stems of a long song and shows during a slow start. "Download all stems" stops when you choose a different song. After a failed split, the page tells you to choose your local file again if it no longer has it.
- The service stops immediately while a separation runs. It stops the Demucs and ffmpeg processes, and the client gets a 503. Before, the server waited for the separation, and Demucs could continue without the server.
- yt-dlp has the JavaScript runtime (Deno) that it needs for all YouTube formats.
- `/health` returns HTTP 200 with the status `degraded` when Redis is not available. It returned 503, but the API works without Redis. The Redis check stops after 2 seconds for each network step.
- `/api/v1/download/{file_id}` and `/info` return the clean file name when the ID has upper-case letters or no hyphens.
- `created_at` in the file information is the time when the file was stored.
- The stem download URLs in the response are URL-encoded. A client that encodes them again must stop.
- A request that the timeout layer stops with a 504 is in the request metrics.
- `API_KEY_HEADER` changes the header name for all routes and for CORS. Before, only `/health` used it.
- Nginx sends `/` to the API information route. It redirected to a path that does not exist. The Nginx body limit is 102 MB, so that a file of 100 MB passes.
- Security log lines are printed one time.
- The scripts in `examples/` send the key from `MUSIC_TOOLS_API_KEY` when it is set.
- A YouTube download stops after `YOUTUBE_DOWNLOAD_TIMEOUT` seconds and returns 504. Before, it continued after the 504 and stored a file that no client knew. The new setting `YOUTUBE_SOCKET_TIMEOUT` (default 30) limits one network operation.
- A YouTube download fails when a part of the audio is not available. Before, it could return a file with a gap.
- `POST /api/v1/cleanup` and `GET /api/v1/stats` no longer stop other requests while they read the disk.
- The `api_active_operations` metric is correct when two or more operations run. `api_errors_total` also counts downloads and separations that fail.
- Memory use no longer grows with each upload.
- A YouTube conversion reads the video information one time. It did this two times before.
- YouTube files are stored as `<file_id> - <title>.<ext>`. The download link works again. The user still sees the clean title as the file name.
- Rate limits now apply. All routes use one shared limiter (`app/core/rate_limit.py`).
- Blocking downloads and Demucs runs no longer stop the event loop.
- A YouTube URL with an unsupported path or query parameter returns 400. A URL on another host returns 422. Neither returns 500. Links with `feature`, `ab_channel` and `si` parameters, and `music.youtube.com` links, are accepted.
- A YouTube link with `list=` downloads one video, not the full playlist.
- `MAX_FILE_SIZE_MB` and `REDIS_URL` now change the values that depend on them.
- The `/download/{file_id}/info` route is reachable.
- Stem output names are sanitized. Names with dots or symbols no longer fail after a long job, and a name cannot leave the job directory.
- Demucs errors and server paths no longer reach the client.
- Metric labels use route templates. The number of series no longer grows with each request.
- The key comparison is constant-time.
- The compose service name matches the Nginx upstream. `psutil`, `slowapi` and `prometheus-client` are in the core dependency lists.
- The `mdx_extra_q` model works with the default requirements. The `demucs[quantized]` extra is now a dependency.
- Removed the unused Celery dependency and the `CELERY_BROKER_URL` and `CELERY_RESULT_BACKEND` settings. Redis is used for rate limit storage only. Set `REDIS_URL` as before.
- A stem separation returns 500 when one of the requested stems fails. It returned a success without that stem before. The partial files are removed.

### Changed
- The Demucs process stays in memory for `DEMUCS_IDLE_SECONDS` (default 300) after a job, so the next job does not load the model again. Set it to 0 to free the memory after each job.
- **BREAKING**: The API needs Python 3.12 or later. The Docker image uses Python 3.12.
- **BREAKING**: A development setup without Docker needs uv 0.13.7 or later and a C compiler with the Python headers (for `diffq`). It works on Linux and on macOS with Apple silicon. Use Docker on Windows and on an Intel Mac.
- The Docker image installs the locked versions and the CPU build of torch. Set `TORCH_VARIANT=gpu` for the CUDA build.
- Docker Compose keeps the Demucs models and the temporary files in the volumes `model_cache` and `temp_data`. A new container does not download the models again.
- The `redis` package must be version 5.0.1 or later.
- The timeout and the metrics no longer add a task and a stream to each request.
- The stems of one job are converted at the same time, not one after the other.
- An upload is copied in 1 MB chunks in a worker thread. The default of `STREAMING_CHUNK_SIZE` is 1048576. It was 8192.
- **BREAKING**: The default of `MAX_CONCURRENT_OPERATIONS` is 1 in each API process. It was 3. Set it in `.env` to run more stem separations at the same time.
- A stem request waits up to `OPERATION_WAIT_SECONDS` (default 30) for a free slot. Before, it returned 503 immediately. The wait is not part of `processing_time_seconds` or the metrics of active operations and processing time. If the client disconnects during the wait, the separation does not start. The checks of the free disk space run after the wait.
- A stem separation that reaches `STEM_SEPARATION_TIMEOUT` returns 504 with that value. The Nginx limit is 1900 seconds, so that the API can send this response.
- `GET /api/v1/download/{file_id}/info` returns `created_at` as an ISO 8601 UTC time (for example `2021-10-18T14:11:30Z`). It was an epoch number in a string.
- Pydantic V2 style: `@field_validator`, `json_schema_extra` and `SettingsConfigDict`. The deprecation warnings are gone. `/health` uses a timezone-aware timestamp. The value now ends with `+00:00`. A monitor that parses the old format must accept this suffix.
- The three old print scripts in the repository root are removed. The new `tests/test_models.py` checks the request models.
- The one-time report files moved to `docs/`.
- **BREAKING**: Failed operations return an error HTTP status with the same body shape: 502 (download failed), 500 (separation failed), 503 with `Retry-After` (server busy or low memory), 507 (disk full).
- Old files are removed by the periodic cleanup job only. They live 48 to 72 hours.
- Browser cookies for yt-dlp are off by default. Set `YOUTUBE_COOKIES_FROM_BROWSER` to turn them on.
- **BREAKING**: Updated file naming convention for better organization
  - YouTube downloads now use video title as filename (no random IDs)
  - Stem files now include original filename with stem suffix
  - Example: `Song Title.mp3` → `Song Title - vocals.mp3`
- Increased filename character limit from 100 to 200 characters
- Enhanced character sanitization for better filesystem compatibility
- **Improved**: Stems parameter now defaults to all stems when empty or null
  - No need to specify `stems=vocals,drums,bass,other` for full separation
  - Empty string, null, or omitted parameter extracts all stems by default
- The API description and the root endpoint no longer claim Celery or progress tracking. Downloads and separations run in worker threads.

### Security
- **BREAKING**: Removed the unauthenticated `/static` mount. Use `/api/v1/download/...`.
- **BREAKING**: `/metrics` needs the `X-API-Key` header when `REQUIRE_API_KEY=true`.
- `/health` shows status only to callers without a valid key. The Redis password is always hidden.

### Added
- A web page at `/ui`: convert a YouTube video or choose a file, download the song, split it into stems, and listen to the stems together in [sync-stem-player](https://github.com/AdarBahar/sync-stem-player) with volume, mute and solo. The Docker image contains the player. Without it, and for a song longer than 12 minutes, each stem has its own simple player. The page asks for an API key when `REQUIRE_API_KEY=true`. It continues a job after a reload.
- The Swagger UI and `openapi.json` show the options of each parameter: a list for `model`, `output_format` and `audio_format`, and examples for `/youtube-to-mp3`. The checks of the API do not change.
- In the Swagger UI, `stems` starts empty and not with the word `string`, which the API rejects. The descriptions of the API and of `/youtube-to-mp3` no longer show as code.
- The repository has `openapi.json`. The OpenAPI schema now lists the error codes, the API key, the audio and text responses, the fields of each JSON response and the `X-Request-ID` header. The Swagger UI has an "Authorize" button. The responses of the API do not change.
- `POST /api/v1/jobs/separate-stems` puts a separation into a queue and returns HTTP 202 after the upload. `GET /api/v1/jobs/{job_id}` returns the state, the progress and the result. `/api/v1/separate-stems` does not change.
- The API returns the stored result when a request is equal to an earlier one (the same video, or the same file, with the same options). The response has the new field `cached`. Set `ENABLE_RESULT_CACHE=false` to do each job again.
- The setting `MAX_OUTPUT_SIZE_MB` limits the size of the output directory. The API removes the results with the oldest last use first, after each job and in the periodic cleanup. It never removes a result from the last 15 minutes. The default 0 means no limit.
- The setting `STEM_MP3_BITRATE_KBPS` (default 192) for the bit rate of MP3 stems. The API does not start with a value that MP3 does not have.
- Each response has the header `X-Request-ID`, and each log line of a request shows the same ID in brackets. A client can send its own `X-Request-ID` (letters, digits, `.`, `_` and `-`, up to 64 characters).
- Comprehensive test suite for filename generation
- Comprehensive test suite for stems parameter default behavior
- Detailed documentation for new naming convention
- Enhanced API documentation with stems parameter behavior examples

## [1.0.0] - 2026-11-21

### Added
- Initial release of Music Tools API as a standalone project
- YouTube to MP3 conversion functionality
  - Support for multiple audio formats (mp3, m4a, wav, flac, aac, opus)
  - Configurable audio quality (0-10 scale)
  - Automatic metadata extraction (title, duration, thumbnail, uploader)
  - Real-time progress tracking
- AI-powered audio stem separation using Meta's Demucs
  - Support for multiple Demucs models (htdemucs, htdemucs_ft, mdx_extra, mdx_extra_q)
  - Separation into vocals, drums, bass, and other instruments
  - Configurable output formats (wav, mp3, flac)
  - GPU acceleration support
- RESTful API with FastAPI framework
  - Automatic OpenAPI documentation (Swagger UI and ReDoc)
  - Comprehensive error handling and validation
  - File upload and download endpoints
- Docker containerization
  - Multi-service Docker Compose setup
  - Redis integration for background tasks
  - Nginx reverse proxy configuration
- Background task processing (Celery is listed as a dependency. The current code does not use it.)
- Automatic file cleanup system
- Health check endpoints
- Comprehensive logging
- Environment-based configuration

### Features
- **YouTube Integration**
  - Video information extraction without download
  - Support for various YouTube URL formats
  - Metadata preservation in downloaded files
  
- **Audio Processing**
  - High-quality audio extraction
  - Format conversion using FFmpeg
  - Batch processing capabilities
  
- **File Management**
  - Secure file handling with unique identifiers
  - Automatic cleanup of temporary and old files
  - Configurable file retention policies
  
- **API Features**
  - CORS support for web applications
  - Comprehensive error responses
  - File size validation
  - Progress tracking for long operations

### Documentation
- Complete API documentation with examples
- Docker deployment guide
- Manual installation instructions
- Configuration reference
- Performance optimization notes
- Contributing guidelines

### Security
- Input validation and sanitization
- Secure file path handling
- Optional API key authentication
- Resource usage limits

### Performance
- Async/await for I/O operations
- Efficient memory usage for large files
- GPU acceleration for AI models
- Configurable resource limits

## Planned

- Playlist download support
- Additional audio formats
- Advanced stem separation options
- User authentication
- Webhook notifications
- Batch API endpoints
- Audio analysis features

---

## Version History

- **1.0.0**: Initial standalone release with core functionality
- **Future releases**: Will follow semantic versioning

## Migration Notes

This is the first standalone release. If migrating from a previous integrated version:

1. Update configuration files to use new environment variables
2. Install dependencies from the new requirements.txt
3. Update any custom integrations to use the new API endpoints
4. Review and update Docker configurations if using containerization

## Support

For questions about changes or upgrade assistance:
- Check the [README](README.md) for current documentation
- Review [API Documentation](API_DOCUMENTATION.md) for endpoint changes
- Open an issue on GitHub for specific problems
