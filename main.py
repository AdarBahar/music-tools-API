"""
Music Tools API - Standalone Audio Processing Service

A complete REST API service for YouTube to MP3 conversion and AI-powered audio stem separation.
This service provides high-quality audio processing capabilities with a simple REST interface.

Features:
- YouTube to MP3 conversion with configurable quality
- AI-powered audio stem separation using Meta's Demucs
- Multiple audio format support
- Downloads and separations run in worker threads
- Automatic file cleanup
- Docker containerization support

Author: Adar Bahar
License: MIT
"""

import os
import logging
import signal
import threading
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, Response, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from app import __version__
from app.api.routes import youtube, stems, downloads, ui
from app.core.config import settings
from app.core.rate_limit import limiter, limit
from app.core.cleanup import start_cleanup_scheduler
from app.core.auth import verify_api_key, has_detail_access, startup_warnings
from app.core.jobs import job_queue
from app.core.memory_management import process_manager
from app.core.metrics import init_metrics
from app.core.middleware import ObservabilityMiddleware, RequestIDMiddleware, TimeoutMiddleware
from app.core.openapi import METRICS_TEXT, document_request_id, errors
from app.core.request_id import HEADER as REQUEST_ID_HEADER, add_request_id_to_logs
from app.models.responses import HealthResponse, ServiceInfo

# Configure logging
add_request_id_to_logs()
logging.basicConfig(
    level=getattr(logging, settings.LOG_LEVEL.upper()),
    format="%(asctime)s - %(name)s - %(levelname)s - [%(request_id)s] %(message)s"
)
logger = logging.getLogger(__name__)

# Configure security logger
security_logger = logging.getLogger("security")
# "python main.py" loads this file two times: as __main__ and, through Uvicorn, as main.
if not security_logger.handlers:
    security_handler = logging.StreamHandler()
    security_handler.setFormatter(
        logging.Formatter("%(asctime)s - SECURITY - %(levelname)s - [%(request_id)s] %(message)s")
    )
    security_logger.addHandler(security_handler)
security_logger.setLevel(logging.INFO)
security_logger.propagate = False  # the root handler would print each line again

def stop_subprocesses_on_signal() -> None:
    """Stop Demucs and ffmpeg when the stop signal arrives.

    Uvicorn waits for the open requests before it runs the shutdown code of the
    application. A separation can take 30 minutes, so that code is too late.
    """
    if threading.current_thread() is not threading.main_thread():
        return  # only the main thread can set a signal handler
    for signum in (signal.SIGTERM, signal.SIGINT):
        server_handler = signal.getsignal(signum)
        if not callable(server_handler):
            continue  # no server that stops on this signal

        def handler(received, frame, server_handler=server_handler):
            process_manager.stop_all()
            server_handler(received, frame)

        signal.signal(signum, handler)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan manager"""
    # Startup
    logger.info("Starting Music Tools API Service...")
    
    # Create necessary directories
    os.makedirs(settings.UPLOAD_DIR, exist_ok=True)
    os.makedirs(settings.OUTPUT_DIR, exist_ok=True)
    os.makedirs(settings.TEMP_DIR, exist_ok=True)
    
    process_manager.stopping = False
    stop_subprocesses_on_signal()

    # Start cleanup scheduler
    start_cleanup_scheduler()
    
    # Initialize metrics system
    init_metrics()
    
    for warning in startup_warnings():
        security_logger.warning(warning)

    job_queue.start()

    logger.info(f"API Service started on {settings.API_HOST}:{settings.API_PORT}")
    yield
    
    # Shutdown
    logger.info("Shutting down Music Tools API Service...")
    process_manager.stop_all()
    await job_queue.stop()


# Create FastAPI app
# Disable documentation endpoints in production (when DEBUG=false)
docs_url = "/docs" if settings.DEBUG else None
redoc_url = "/redoc" if settings.DEBUG else None
openapi_url = "/openapi.json" if settings.DEBUG else None

app = FastAPI(
    title="Music Tools API",
    description="""\
A standalone REST API service for audio processing that provides:

🎵 **YouTube to MP3 Conversion**
- Convert YouTube videos to high-quality MP3 files
- Multiple audio format support (mp3, m4a, wav, flac, aac, opus)
- Configurable audio quality and metadata extraction

🎛️ **AI-Powered Audio Stem Separation**
- Separate audio into vocals, drums, bass, and other instruments
- Multiple Demucs model support for different use cases
- GPU acceleration support for faster processing

📊 **Features**
- Downloads and separations run in worker threads
- Automatic file cleanup
- Comprehensive error handling

Each response has the header `X-Request-ID`. A client can send its own ID in the same header:
1 to 64 letters, digits, `.`, `_` or `-`.
""",
    version=__version__,
    contact={
        "name": "Adar Bahar",
        "url": "https://github.com/AdarBahar/music-tools-api",
        "email": "adar@bahar.co.il",
    },
    license_info={
        "name": "MIT License",
        "url": "https://opensource.org/licenses/MIT",
    },
    docs_url=docs_url,
    redoc_url=redoc_url,
    openapi_url=openapi_url,
    lifespan=lifespan
)
document_request_id(app)

# Add CORS middleware with proper security configuration
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins_list,  # Specific domains only
    allow_credentials=False,  # Disable credentials for security
    allow_methods=["GET", "POST"],  # Only required methods
    allow_headers=[settings.API_KEY_HEADER, "Content-Type", REQUEST_ID_HEADER],  # Required headers only
    expose_headers=[REQUEST_ID_HEADER],  # A browser hides other headers from the page
)

# Add rate limiter to app state and exception handler
if limiter:
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
    logger.info("Rate limiting middleware configured")

# The last middleware is the outer one, so the metrics also have the 504 of the timeout.
app.add_middleware(TimeoutMiddleware)
app.add_middleware(ObservabilityMiddleware)
app.add_middleware(RequestIDMiddleware)


@app.exception_handler(Exception)
async def unhandled_error(request: Request, exc: Exception) -> PlainTextResponse:
    """The default 500 of Starlette, with the request ID."""
    return PlainTextResponse("Internal Server Error", status_code=500,
                             headers={REQUEST_ID_HEADER: request.scope.get("request_id", "")})


# Include API routes
app.include_router(youtube.router, prefix="/api/v1", tags=["YouTube"])
app.include_router(stems.router, prefix="/api/v1", tags=["Stem Separation"])
app.include_router(downloads.router, prefix="/api/v1", tags=["Downloads"])
app.include_router(ui.router)
ui.mount_player(app)

# Output files are NOT mounted as static files. A static mount skips API key
# authentication. Use the authenticated /api/v1/download routes instead.


@app.get("/", responses={200: {"model": ServiceInfo}} | errors(429))
@limit(settings.RATE_LIMIT_INFO_OPERATIONS)
async def root(request: Request):
    """
    Root endpoint with API information

    Returns basic information about the Music Tools API service including
    available endpoints and documentation links.
    """
    documentation = {
        "enabled": bool(settings.DEBUG),
        "swagger_ui": "/docs" if settings.DEBUG else None,
        "redoc": "/redoc" if settings.DEBUG else None,
    }

    return {
        "name": "Music Tools API",
        "description": "Standalone audio processing service for YouTube to MP3 conversion and AI-powered stem separation",
        "version": __version__,
        "status": "running",
        "documentation": documentation,
        "endpoints": {
            "web_page": "/ui",
            "youtube_to_mp3": "/api/v1/youtube-to-mp3",
            "youtube_info": "/api/v1/youtube-info",
            "separate_stems": "/api/v1/separate-stems",
            "separate_stems_job": "/api/v1/jobs/separate-stems",
            "job_status": "/api/v1/jobs/{job_id}",
            "download": "/api/v1/download/{file_id}",
            "health": "/health",
            "metrics": "/metrics",
            "stats": "/api/v1/stats"
        },
        "features": [
            "YouTube to MP3 conversion",
            "AI-powered audio stem separation",
            "Multiple audio format support",
            "Downloads and separations run in worker threads",
            "Automatic file cleanup"
        ]
    }


def _redact_url(url: str) -> str:
    """Remove the user name and password from a URL."""
    from urllib.parse import urlsplit, urlunsplit
    parts = urlsplit(url)
    if parts.username or parts.password:
        host = parts.hostname or ""
        if parts.port:
            host = f"{host}:{parts.port}"
        parts = parts._replace(netloc=f"***@{host}")
    return urlunsplit(parts)


@app.get("/health", responses={
    200: {"model": HealthResponse, "description": "The status is healthy or degraded"},
    503: {"model": HealthResponse, "description": "The status is unhealthy"},
} | errors(429), openapi_extra={"security": [{}, {"ApiKey": []}]})  # the key is optional
@limit(settings.RATE_LIMIT_INFO_OPERATIONS)
async def health_check(request: Request):
    """
    Comprehensive health check endpoint
    
    Returns detailed health information including:
    - Service status
    - Redis connectivity 
    - Disk space availability
    - Memory usage
    - System dependencies
    """
    from datetime import datetime, timezone
    import shutil
    from fastapi.responses import JSONResponse
    
    health_status = {
        "status": "healthy",
        "service": "music-tools-api",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "version": __version__,
        "checks": {}
    }
    
    # Check Redis connectivity (only if rate limiting is enabled)
    if settings.ENABLE_RATE_LIMITING:
        try:
            # Try to import redis client
            import redis.asyncio as redis
            redis_client = redis.from_url(
                settings.REDIS_URL, socket_connect_timeout=2, socket_timeout=2
            )
            try:
                await redis_client.ping()
            finally:
                await redis_client.aclose()
            health_status["checks"]["redis"] = {
                "status": "healthy",
                "url": _redact_url(settings.REDIS_URL)
            }
        except ImportError:
            health_status["checks"]["redis"] = {
                "status": "not_available",
                "message": "Redis client not installed"
            }
        except Exception as e:
            health_status["checks"]["redis"] = {
                "status": "unhealthy", 
                "error": str(e),
                "url": _redact_url(settings.REDIS_URL)
            }
            # The rate limiter uses memory storage without Redis, so the service still works.
            health_status["status"] = "degraded"
    else:
        health_status["checks"]["redis"] = {
            "status": "disabled",
            "message": "Rate limiting disabled"
        }
    
    # Check disk space
    try:
        total, used, free = shutil.disk_usage(settings.BASE_DIR)
        free_gb = free / (1024**3)
        total_gb = total / (1024**3)
        usage_percent = (used / total) * 100
        
        disk_healthy = free_gb > 1.0 and usage_percent < 95  # At least 1GB free and <95% full
        
        health_status["checks"]["disk_space"] = {
            "status": "healthy" if disk_healthy else "unhealthy",
            "free_gb": round(free_gb, 2),
            "total_gb": round(total_gb, 2), 
            "usage_percent": round(usage_percent, 1)
        }
        
        if not disk_healthy:
            health_status["status"] = "unhealthy"
            
    except Exception as e:
        health_status["checks"]["disk_space"] = {
            "status": "unhealthy",
            "error": str(e)
        }
        health_status["status"] = "unhealthy"
    
    # Check memory usage
    try:
        import psutil
        memory = psutil.virtual_memory()
        process = psutil.Process()
        process_memory_mb = process.memory_info().rss / (1024 * 1024)
        
        memory_healthy = (
            memory.percent < 90 and  # System memory < 90%
            process_memory_mb < settings.MEMORY_LIMIT_MB  # Process within limits
        )
        
        health_status["checks"]["memory"] = {
            "status": "healthy" if memory_healthy else "warning",
            "system_usage_percent": round(memory.percent, 1),
            "process_memory_mb": round(process_memory_mb, 1),
            "memory_limit_mb": settings.MEMORY_LIMIT_MB
        }
        
        if not memory_healthy:
            if health_status["status"] == "healthy":
                health_status["status"] = "degraded"
            
    except ImportError:
        health_status["checks"]["memory"] = {
            "status": "not_available",
            "message": "psutil not installed"
        }
    except Exception as e:
        health_status["checks"]["memory"] = {
            "status": "unhealthy",
            "error": str(e)
        }
        health_status["status"] = "unhealthy"
    
    # Check directory accessibility
    for dir_name, dir_path in [
        ("uploads", settings.UPLOAD_DIR),
        ("outputs", settings.OUTPUT_DIR), 
        ("temp", settings.TEMP_DIR)
    ]:
        try:
            dir_path.mkdir(exist_ok=True)
            accessible = dir_path.exists() and dir_path.is_dir()
            health_status["checks"][f"{dir_name}_directory"] = {
                "status": "healthy" if accessible else "unhealthy",
                "path": str(dir_path),
                "exists": accessible
            }
            if not accessible:
                health_status["status"] = "unhealthy"
        except Exception as e:
            health_status["checks"][f"{dir_name}_directory"] = {
                "status": "unhealthy",
                "path": str(dir_path),
                "error": str(e)
            }
            health_status["status"] = "unhealthy"
    
    # Callers without a valid key get the status only. Paths, URLs and error
    # text stay private.
    if not has_detail_access(request.headers.get(settings.API_KEY_HEADER)):
        health_status["checks"] = {
            name: {"status": check.get("status")}
            for name, check in health_status["checks"].items()
        }

    # Return appropriate HTTP status code
    status_code = {
        "healthy": 200,
        "degraded": 200,  # Still operational but with warnings
        "unhealthy": 503  # Service unavailable
    }.get(health_status["status"], 503)
    
    return JSONResponse(health_status, status_code=status_code)


@app.get("/metrics", dependencies=[Depends(verify_api_key)], response_class=Response,
         responses=METRICS_TEXT | errors(401))
async def get_metrics():
    """
    Prometheus metrics endpoint
    
    Returns metrics in Prometheus format for monitoring systems.
    Includes:
    - Request counts and durations
    - Memory usage statistics
    - Processing times for operations
    - Error counts
    - Active operation counts
    """
    try:
        from prometheus_client import generate_latest, CONTENT_TYPE_LATEST
        from app.core.metrics import metrics_available, update_memory_metrics
        
        if not metrics_available():
            return Response(
                content="# Metrics not available - prometheus_client not installed\n",
                media_type="text/plain"
            )
        
        # Update memory metrics before generating output
        update_memory_metrics(force=True)
        
        # Generate Prometheus metrics
        metrics_data = generate_latest()
        
        return Response(
            content=metrics_data,
            media_type=CONTENT_TYPE_LATEST
        )
        
    except ImportError:
        return Response(
            content="# Metrics not available - prometheus_client not installed\n", 
            media_type="text/plain"
        )
    except Exception as e:
        logger.error(f"Error generating metrics: {e}")
        return Response(
            content="# Error generating metrics\n",
            media_type="text/plain"
        )


def main():
    """
    Main entry point for the Music Tools API service.

    This function can be called directly or used as a console script entry point.
    It starts the FastAPI application using Uvicorn with configuration from settings.
    """
    import uvicorn

    logger.info("Starting Music Tools API service...")
    logger.info(f"Configuration: Host={settings.API_HOST}, Port={settings.API_PORT}, Debug={settings.DEBUG}")

    uvicorn.run(
        "main:app",
        host=settings.API_HOST,
        port=settings.API_PORT,
        reload=settings.DEBUG,
        log_level="info" if not settings.DEBUG else "debug"
    )


if __name__ == "__main__":
    main()
