"""
Stem separation API routes
"""

import os
import logging
import uuid
from pathlib import Path
from typing import Optional, Union
from urllib.parse import quote
import anyio
from fastapi import APIRouter, UploadFile, File, Form, HTTPException, Depends, Path as PathParam, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.core.rate_limit import limit
from app.core.request_guard import guarded_route, upload_body_limit
from app.core.openapi import RETRY_AFTER, errors
from app.models.responses import (
    ErrorDetail, FormatsResponse, JobResponse, ModelsResponse, RequestTimeoutError, StemSeparationResponse, StemFiles
)
from app.services.stem_service import (
    DEMUCS_STEMS, StemSeparationService, SecurityError, InsufficientStorageError, ClientDisconnectedError
)
from app.core.auth import verify_api_key
from app.core.cleanup import temp_file_manager
from app.core.jobs import STOPPED, QueueFullError, job_queue, read_job
from app.core.memory_management import streaming_handler, OperationLimitError, ServerStoppingError
from app.core.metrics import MetricsContext
from app.core.upload_validation import upload_validator

# Use Uvicorn's configured logger so logs reliably appear in journalctl/systemd.
logger = logging.getLogger("uvicorn.error")
# The guard checks the key, the rate limit and the size before the body is read.
router = APIRouter(route_class=guarded_route(upload_body_limit))

# The form fields of the two separation routes. "enum" is only for the schema, where it
# makes a list in the Swagger UI. _store_upload makes the check.
_FILE = File(..., description="Audio file to separate: " + ", ".join(
    extension.lstrip(".") for extension in settings.ALLOWED_AUDIO_EXTENSIONS))
_MODEL = Form(
    default=settings.DEFAULT_DEMUCS_MODEL,
    description="Demucs model. htdemucs: the standard model. htdemucs_ft: fine-tuned, about four times slower. "
                "mdx_extra: trained with extra data. mdx_extra_q: a smaller version of mdx_extra.",
    json_schema_extra={"enum": settings.supported_demucs_models_list}
)
_OUTPUT_FORMAT = Form(
    default=settings.DEFAULT_STEM_FORMAT,
    description="Format of the stems. wav: uncompressed. flac: lossless. mp3: the smallest files.",
    json_schema_extra={"enum": settings.SUPPORTED_STEM_FORMATS}
)
_STEMS = Form(
    default=None,
    description=f"One or more of {', '.join(DEMUCS_STEMS)}, with a comma between them. "
                "For example: vocals or vocals,drums. Empty: all stems.",
    json_schema_extra={"example": ""}  # else the Swagger UI sends the word "string"
)

# A separation that fails has the body of a success. The other errors have "detail", but the
# rate limit and the time limit have "error". A generated client can use the first model
# that fits, so the model with more required fields comes first.
_SEPARATION_ERRORS = errors(400, 401, 413, 429, 507) | {
    500: {"model": Union[StemSeparationResponse, ErrorDetail], "description": "The separation failed"},
    503: {"model": Union[StemSeparationResponse, ErrorDetail], "headers": RETRY_AFTER,
          "description": "The server is busy, has too little free memory, or stops"},
    504: {"model": Union[RequestTimeoutError, StemSeparationResponse],
          "description": "The separation took too long"},
}
_QUEUE_ERRORS = errors(400, 401, 413, 429, 500) | {
    503: {"model": ErrorDetail, "headers": RETRY_AFTER, "description": "The queue is full"},
}


async def _client_left(request: Request) -> bool:
    """Return True if the client disconnected. Call it after the body is read."""
    # Skip the messages that are left before the disconnect. Do not wait longer than 0.1 s.
    with anyio.move_on_after(0.1):
        while (await request.receive())["type"] != "http.disconnect":
            pass
        return True
    return False


async def _store_upload(
    file: UploadFile, model: str, output_format: str, stems: Optional[str]
) -> tuple[Path, Optional[list[str]]]:
    """Check the request and store the file. Return its path and the list of stems."""
    logger.info(f"Stem separation request received: model={model}, format={output_format}, stems={stems}")
    logger.info(f"File info: filename={file.filename}, content_type={file.content_type}")

    if model not in settings.supported_demucs_models_list:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported model. Supported: {settings.supported_demucs_models_list}"
        )
    if output_format not in settings.SUPPORTED_STEM_FORMATS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported format. Supported: {settings.SUPPORTED_STEM_FORMATS}"
        )
    # An empty value selects all stems.
    requested_stems = [s.strip() for s in (stems or "").split(",") if s.strip()] or None
    for stem in requested_stems or []:
        if stem not in DEMUCS_STEMS:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid stem '{stem}'. Valid stems: {list(DEMUCS_STEMS)}"
            )

    # Validate the file type, content and size. Raises HTTPException on failure.
    file_size = await upload_validator.validate_and_get_size(file)
    logger.info(f"File validation passed: {file.filename} ({file_size / (1024*1024):.2f}MB)")
    await file.seek(0)

    # Stream the upload to a temporary file to avoid loading it into memory.
    return await streaming_handler.stream_upload_to_temp(file), requested_stems


async def _separate(
    audio_path: Path, model: str, output_format: str, stems: Optional[list[str]],
    filename: Optional[str], request: Optional[Request] = None, **options
) -> tuple[int, StemSeparationResponse]:
    """Run the separation. Return the HTTP status and the response body.

    With `request`, the job does not start if the client left during the wait.
    """
    try:
        with MetricsContext("stem_separation", wait_for_start=True) as metrics:
            async def before_start():
                if request is not None and await _client_left(request):
                    raise ClientDisconnectedError()
                metrics.start()

            result = await StemSeparationService().separate_stems(
                audio_file_path=str(audio_path),
                model=model,
                output_format=output_format,
                stems=stems,
                original_filename=filename,
                before_start=before_start,
                **options
            )
            if not result['success']:
                metrics.record_failure()

        if not result['success']:
            # Keep the same body shape as a success, with an error status code.
            return result.get('status_code', 500), StemSeparationResponse(
                success=False,
                error=result.get('error', 'Unknown error occurred')
            )

        # The periodic cleanup job removes the files after FILE_RETENTION_HOURS.
        urls = {
            name: f"/api/v1/download/{result['job_id']}/{quote(os.path.basename(path))}"
            for name, path in result['stem_files'].items()
        }
        return 200, StemSeparationResponse(
            success=True,
            message="Stems separated successfully",
            job_id=result['job_id'],
            stems=StemFiles(**urls),
            processing_time_seconds=result['processing_time_seconds'],
            cached=result.get('cached', False)
        )

    except SecurityError as e:
        logger.error(f"Security validation failed: {type(e).__name__}")
        raise HTTPException(status_code=400, detail="Invalid request parameters")
    except ClientDisconnectedError:
        logger.info("The client left before the separation started")
        raise HTTPException(status_code=499, detail="Client closed the request")
    except InsufficientStorageError:
        raise HTTPException(
            status_code=507,
            detail="The server has too little free disk space for this job"
        )
    except ServerStoppingError:
        raise HTTPException(status_code=503, detail=STOPPED, headers={"Retry-After": "30"})
    except OperationLimitError as e:
        logger.warning(f"Server busy: {e}")
        raise HTTPException(
            status_code=503,
            detail="The server is busy. Try again later.",
            headers={"Retry-After": "30"}
        )


def _internal_error(error: Exception) -> HTTPException:
    logger.error(f"Error in a stem separation request: {type(error).__name__}", exc_info=error)
    return HTTPException(status_code=500, detail="Internal server error")


@router.post(
    "/separate-stems",
    response_model=StemSeparationResponse,
    summary="Separate audio into stems",
    description="Upload an audio file and separate it into individual stems (vocals, drums, bass, other) using AI. Requires authentication when enabled.",
    responses=_SEPARATION_ERRORS,
    dependencies=[Depends(verify_api_key)]
)
@limit(settings.RATE_LIMIT_HEAVY_OPERATIONS)
async def separate_stems(
    request: Request,
    file: UploadFile = _FILE,
    model: str = _MODEL,
    output_format: str = _OUTPUT_FORMAT,
    stems: Optional[str] = _STEMS
) -> StemSeparationResponse:
    """
    Separate audio file into stems
    
    - **file**: Audio file to upload (MP3, WAV, FLAC, M4A, etc.)
    - **model**: Demucs model to use (htdemucs, htdemucs_ft, mdx_extra, etc.)
    - **output_format**: Output format for stems (wav, mp3, flac)
    - **stems**: Specific stems to extract (comma-separated: vocals,drums,bass,other). If empty or null, extracts all stems.
    
    The request stays open until the separation ends. Returns the download URLs.
    """
    try:
        path, requested_stems = await _store_upload(file, model, output_format, stems)
        async with temp_file_manager(str(path)):
            status, body = await _separate(
                path, model, output_format, requested_stems, file.filename, request=request)
        return body if status == 200 else JSONResponse(status_code=status, content=body.model_dump())
    except HTTPException:
        raise
    except Exception as e:
        raise _internal_error(e)


def _job_response(job: dict) -> JobResponse:
    return JobResponse(status_url=f"/api/v1/jobs/{job['job_id']}", **job)


@router.post(
    "/jobs/separate-stems",
    response_model=JobResponse,
    status_code=202,
    summary="Separate audio into stems in the background",
    description="The same as /separate-stems, but the response arrives after the upload. Read the state of the job at status_url.",
    responses=_QUEUE_ERRORS,
    dependencies=[Depends(verify_api_key)]
)
@limit(settings.RATE_LIMIT_HEAVY_OPERATIONS)
async def queue_stem_separation(
    request: Request,
    file: UploadFile = _FILE,
    model: str = _MODEL,
    output_format: str = _OUTPUT_FORMAT,
    stems: Optional[str] = _STEMS
) -> JobResponse:
    """Put a separation into the queue. The parameters are the same as for /separate-stems."""
    try:
        job_queue.check_space()
        path, requested_stems = await _store_upload(file, model, output_format, stems)
        filename = file.filename

        async def run(store_progress) -> dict:
            try:
                status, body = await _separate(
                    path, model, output_format, requested_stems, filename,
                    on_progress=store_progress, wait_without_limit=True)
            except HTTPException as e:
                return {"status": "failed", "error": e.detail, "status_code": e.status_code}
            if status != 200:
                return {"status": "failed", "error": body.error, "status_code": status}
            return {"status": "completed", "progress": 1.0, "result": body.model_dump()}

        job = await job_queue.add(run, on_end=lambda: path.unlink(missing_ok=True))
        return _job_response(job)
    except QueueFullError:
        raise HTTPException(
            status_code=503,
            detail="The queue is full. Try again later.",
            headers={"Retry-After": "60"}
        )
    except HTTPException:
        raise
    except Exception as e:
        raise _internal_error(e)


@router.get(
    "/jobs/{job_id}",
    response_model=JobResponse,
    summary="Get the state of a job",
    description="The status is queued, running, completed or failed. A completed job has the result.",
    responses=errors(401, 404, 429, 500),
    dependencies=[Depends(verify_api_key)]
)
@limit(settings.RATE_LIMIT_INFO_OPERATIONS)
async def get_job(request: Request, job_id: uuid.UUID = PathParam(description="The job_id from /jobs/separate-stems")) -> JobResponse:
    """Get the state and the progress of a job from /jobs/separate-stems."""
    try:
        job = await run_in_threadpool(read_job, str(job_id))
    except Exception as e:
        raise _internal_error(e)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return _job_response(job)


@router.get(
    "/models",
    summary="Get available Demucs models",
    description="List all available Demucs models for stem separation. Requires authentication when enabled.",
    responses={200: {"model": ModelsResponse}} | errors(401, 429),
    dependencies=[Depends(verify_api_key)]
)
@limit(settings.RATE_LIMIT_INFO_OPERATIONS)
async def get_available_models(request: Request):
    """
    Get list of available Demucs models
    
    Returns a list of supported models with descriptions.
    """
    models_info = {
        "htdemucs": {
            "name": "htdemucs",
            "description": "Hybrid Transformer Demucs - Best overall quality",
            "recommended": True
        },
        "htdemucs_ft": {
            "name": "htdemucs_ft",
            "description": "Fine-tuned Hybrid Transformer Demucs - Improved vocals",
            "recommended": False
        },
        "mdx_extra": {
            "name": "mdx_extra",
            "description": "MDX Extra - Good for electronic music",
            "recommended": False
        },
        "mdx_extra_q": {
            "name": "mdx_extra_q",
            "description": "MDX Extra Quantized - Faster processing",
            "recommended": False
        }
    }
    
    available_models = []
    for model in settings.supported_demucs_models_list:
        if model in models_info:
            available_models.append(models_info[model])
        else:
            available_models.append({
                "name": model,
                "description": f"Demucs model: {model}",
                "recommended": False
            })
    
    return {
        "success": True,
        "models": available_models,
        "default_model": settings.DEFAULT_DEMUCS_MODEL
    }


@router.get(
    "/formats",
    summary="Get supported output formats",
    description="List all supported output formats for stems. Requires authentication when enabled.",
    responses={200: {"model": FormatsResponse}} | errors(401),
    dependencies=[Depends(verify_api_key)]
)
async def get_supported_formats():
    """
    Get list of supported output formats
    
    Returns a list of supported audio formats for stem output.
    """
    formats_info = {
        "wav": {
            "format": "wav",
            "description": "WAV - Uncompressed, highest quality",
            "file_size": "Large",
            "recommended": True
        },
        "mp3": {
            "format": "mp3",
            "description": "MP3 - Compressed, good quality, smaller files",
            "file_size": "Medium",
            "recommended": False
        },
        "flac": {
            "format": "flac",
            "description": "FLAC - Lossless compression",
            "file_size": "Medium-Large",
            "recommended": False
        }
    }
    
    available_formats = []
    for format_name in settings.SUPPORTED_STEM_FORMATS:
        if format_name in formats_info:
            available_formats.append(formats_info[format_name])
        else:
            available_formats.append({
                "format": format_name,
                "description": f"Audio format: {format_name}",
                "file_size": "Unknown",
                "recommended": False
            })
    
    return {
        "success": True,
        "formats": available_formats,
        "default_format": settings.DEFAULT_STEM_FORMAT
    }
