"""
Memory management utilities for audio processing operations
"""

import os
import gc
import psutil
import anyio
import asyncio
import subprocess
import threading
import time
import logging
import tempfile
from pathlib import Path
from contextlib import asynccontextmanager
from contextvars import copy_context
from dataclasses import dataclass

from .config import settings

logger = logging.getLogger(__name__)


class OperationLimitError(RuntimeError):
    """Raised when the server cannot start a new heavy operation now."""


class ServerStoppingError(OperationLimitError):
    """Raised for a job that the shutdown of the server stops."""


@dataclass
class MemoryStats:
    """Memory usage statistics"""
    total_memory_mb: float
    available_memory_mb: float
    used_memory_mb: float
    used_percentage: float
    process_memory_mb: float
    

class MemoryMonitor:
    """Monitor system and process memory usage"""
    
    def __init__(self):
        self.process = psutil.Process()
        self.is_monitoring = False
        self.memory_alerts = []
        
    def get_memory_stats(self) -> MemoryStats:
        """Get current memory statistics"""
        try:
            # System memory
            memory = psutil.virtual_memory()
            
            # Process memory
            process_memory = self.process.memory_info()
            
            return MemoryStats(
                total_memory_mb=memory.total / 1024 / 1024,
                available_memory_mb=memory.available / 1024 / 1024,
                used_memory_mb=memory.used / 1024 / 1024,
                used_percentage=memory.percent,
                process_memory_mb=process_memory.rss / 1024 / 1024
            )
        except Exception as e:
            logger.error(f"Error getting memory stats: {e}")
            return MemoryStats(0, 0, 0, 0, 0)
    
    def check_memory_available(self, required_mb: int) -> bool:
        """Check if enough memory is available for operation"""
        stats = self.get_memory_stats()
        
        # Check system memory
        if stats.available_memory_mb < required_mb:
            logger.warning(f"Insufficient system memory: {stats.available_memory_mb}MB available, {required_mb}MB required")
            return False
            
        # Check process memory limit
        if stats.process_memory_mb + required_mb > settings.MEMORY_LIMIT_MB:
            logger.warning(f"Process memory limit exceeded: {stats.process_memory_mb}MB + {required_mb}MB > {settings.MEMORY_LIMIT_MB}MB")
            return False
            
        return True
    
    def check_memory_warning(self) -> bool:
        """Check if memory usage is approaching warning threshold"""
        stats = self.get_memory_stats()
        
        if stats.process_memory_mb > settings.MEMORY_WARNING_THRESHOLD_MB:
            logger.warning(f"Memory usage warning: {stats.process_memory_mb}MB > {settings.MEMORY_WARNING_THRESHOLD_MB}MB threshold")
            return True
            
        return False


class StreamingFileHandler:
    """Handle file uploads with streaming to avoid loading entire file into memory"""
    
    @staticmethod
    async def stream_upload_to_temp(upload_file, chunk_size: int = None) -> Path:
        """
        Stream uploaded file to temporary file without loading into memory
        
        Args:
            upload_file: FastAPI UploadFile object
            chunk_size: Size of chunks to read (default from settings)
            
        Returns:
            Path to temporary file
        """
        if chunk_size is None:
            chunk_size = settings.STREAMING_CHUNK_SIZE
        
        # Create temporary file
        suffix = Path(upload_file.filename or "audio").suffix or ".tmp"
        temp_fd, temp_path = tempfile.mkstemp(suffix=suffix, dir=settings.TEMP_DIR)
        
        def _copy() -> int:
            total_size = 0
            with os.fdopen(temp_fd, 'wb') as temp_file:
                while chunk := upload_file.file.read(chunk_size):
                    total_size += len(chunk)
                    if total_size > settings.MAX_FILE_SIZE_BYTES:
                        raise ValueError(f"File size exceeds limit: {total_size} > {settings.MAX_FILE_SIZE_BYTES}")
                    temp_file.write(chunk)
            return total_size

        try:
            # One worker thread does the full copy. The reads and writes block.
            total_size = await asyncio.to_thread(_copy)
            logger.info(f"Streamed upload to temporary file: {temp_path} ({total_size} bytes)")
            return Path(temp_path)
            
        except Exception:
            # Clean up on error
            try:
                os.unlink(temp_path)
            except OSError:
                pass
            raise


class ProcessResourceManager:
    """Manage memory and CPU resources for subprocess operations"""
    
    def __init__(self):
        self.stopping = False
        self._processes = set()
        self._lock = threading.RLock()  # a second signal can arrive in stop_all()

    def start(self, cmd: list, operation_name: str, **options) -> subprocess.Popen:
        """Start a subprocess that stop_all() can stop. The output is text."""
        with self._lock:
            if self.stopping:
                raise ServerStoppingError("The server stops")
            process = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **options
            )
            self._processes = {p for p in self._processes if p.poll() is None} | {process}
        self.monitor_process(process, operation_name)
        return process

    def stop_all(self) -> None:
        """Stop the running subprocesses and refuse new ones."""
        with self._lock:
            self.stopping = True
            running = [p for p in self._processes if p.poll() is None]
            for process in running:
                process.kill()
        if running:
            logger.warning(f"Stopped {len(running)} running subprocesses for the shutdown")
    
    def monitor_process(self, process, operation_name: str):
        """Monitor a subprocess for memory usage"""
        def _monitor():
            try:
                proc = psutil.Process(process.pid)
                max_memory = 0
                
                while process.poll() is None:
                    try:
                        memory_mb = proc.memory_info().rss / 1024 / 1024
                        max_memory = max(max_memory, memory_mb)
                        
                        if memory_mb > settings.PROCESS_MEMORY_LIMIT_MB:
                            logger.error(f"Process {operation_name} (PID {process.pid}) exceeded memory limit: {memory_mb}MB")
                            process.terminate()
                            break
                        
                        time.sleep(settings.MEMORY_CHECK_INTERVAL)
                        
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        break
                
                logger.info(f"Process {operation_name} (PID {process.pid}) completed. Peak memory usage: {max_memory:.1f}MB")
                
            except Exception as e:
                logger.error(f"Error monitoring process {operation_name}: {e}")
        
        # Start monitoring in background thread
        # The context has the request ID for the log. A new thread does not copy it.
        monitor_thread = threading.Thread(target=copy_context().run, args=(_monitor,), daemon=True)
        monitor_thread.start()


class ConcurrentOperationLimiter:
    """Limit concurrent heavy operations to prevent memory exhaustion"""
    
    def __init__(self):
        self.active_operations = 0
        self.slot_released = asyncio.Condition()
        self.memory_monitor = MemoryMonitor()
    
    @asynccontextmanager
    async def acquire_operation_slot(self, operation_name: str, estimated_memory_mb: int,
                                     wait_without_limit: bool = False):
        """
        Acquire a slot for heavy operation with memory checking

        Waits up to OPERATION_WAIT_SECONDS for a free slot, then raises
        OperationLimitError.
        
        Args:
            operation_name: Name of the operation for logging
            estimated_memory_mb: Estimated memory usage
            wait_without_limit: For a job from the queue, where no client waits
        """
        def slot_is_free():
            return self.active_operations < settings.MAX_CONCURRENT_OPERATIONS

        async with self.slot_released:
            # Check concurrent operation limit
            if not slot_is_free():
                logger.info(f"Operation {operation_name} waits for a free slot")
                # Not asyncio.wait_for: before Python 3.12 it can keep the lock after a cancellation.
                with anyio.move_on_after(None if wait_without_limit else settings.OPERATION_WAIT_SECONDS):
                    await self.slot_released.wait_for(slot_is_free)
            if not slot_is_free():
                raise OperationLimitError(f"Maximum concurrent operations reached: {self.active_operations}/{settings.MAX_CONCURRENT_OPERATIONS}")
            
            # Check memory availability
            if not self.memory_monitor.check_memory_available(estimated_memory_mb):
                raise OperationLimitError(f"Insufficient memory for operation {operation_name}: requires {estimated_memory_mb}MB")
            
            self.active_operations += 1
            logger.info(f"Started operation {operation_name} ({self.active_operations}/{settings.MAX_CONCURRENT_OPERATIONS} active)")
        
        try:
            yield
        finally:
            async with self.slot_released:
                self.active_operations -= 1
                self.slot_released.notify_all()
                logger.info(f"Completed operation {operation_name} ({self.active_operations}/{settings.MAX_CONCURRENT_OPERATIONS} active)")
                
                # Force cleanup after heavy operation
                gc.collect()


class MemoryEfficientProcessor:
    """Memory-efficient file processing utilities"""
    
    @staticmethod
    async def copy_file_chunked(src_path: Path, dst_path: Path, chunk_size: int = None) -> None:
        """
        Copy file in chunks to avoid loading entire file into memory
        
        Args:
            src_path: Source file path
            dst_path: Destination file path
            chunk_size: Size of chunks to copy
        """
        if chunk_size is None:
            chunk_size = settings.STREAMING_CHUNK_SIZE
        
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        
        def _copy():
            with open(src_path, 'rb') as src, open(dst_path, 'wb') as dst:
                while True:
                    chunk = src.read(chunk_size)
                    if not chunk:
                        break
                    dst.write(chunk)
        
        # Run in a worker thread to avoid blocking the event loop
        await asyncio.to_thread(_copy)
    
    @staticmethod
    def estimate_processing_memory(file_size_bytes: int, operation_type: str) -> int:
        """
        Estimate memory requirements for different operations
        
        Args:
            file_size_bytes: Input file size in bytes
            operation_type: Type of operation ('stem_separation', 'format_conversion', etc.)
            
        Returns:
            Estimated memory usage in MB
        """
        file_size_mb = file_size_bytes / 1024 / 1024
        
        if operation_type == 'stem_separation':
            # Demucs typically uses 3-5x file size in memory
            return int(file_size_mb * 4)
        elif operation_type == 'format_conversion':
            # FFmpeg uses roughly 2x file size
            return int(file_size_mb * 2)
        else:
            # Default estimate
            return int(file_size_mb * 2)


# Global instances
memory_monitor = MemoryMonitor()
operation_limiter = ConcurrentOperationLimiter()
process_manager = ProcessResourceManager()
streaming_handler = StreamingFileHandler()
efficient_processor = MemoryEfficientProcessor()