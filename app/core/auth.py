"""
Authentication and authorization utilities
"""

import logging
import hashlib
import hmac
import ipaddress
from typing import Optional
from fastapi import HTTPException, Header, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

from app.core.config import settings

logger = logging.getLogger(__name__)
security = HTTPBearer(auto_error=False)


class AuthenticationError(HTTPException):
    """Custom authentication error"""
    def __init__(self, detail: str = "Authentication failed"):
        super().__init__(status_code=401, detail=detail)


def is_api_key_valid(api_key: Optional[str]) -> bool:
    """Check a key against the configured keys in constant time."""
    if not api_key:
        return False
    key_valid = False
    for valid_key in settings.valid_api_keys_list:
        if hmac.compare_digest(api_key.encode(), valid_key.encode()):
            key_valid = True
    return key_valid


def has_detail_access(api_key: Optional[str]) -> bool:
    """True when the caller may see internal details (no key needed if auth is off)."""
    return (not settings.REQUIRE_API_KEY) or is_api_key_valid(api_key)


def startup_warnings() -> list:
    """Return the problems of the security settings that an operator must see."""
    warnings = []
    if settings.REQUIRE_API_KEY:
        if not settings.valid_api_keys_list:
            warnings.append("REQUIRE_API_KEY is true, but VALID_API_KEYS is empty. "
                            "The API refuses each request that needs a key.")
    elif not _is_loopback(settings.API_HOST):
        warnings.append(f"API key checks are OFF and the API listens on {settings.API_HOST}. "
                        "Each client that can connect can use all routes. "
                        "Set REQUIRE_API_KEY=true and VALID_API_KEYS.")
    if not settings.supported_demucs_models_list:
        warnings.append("DEMUCS_MODELS_ALLOWLIST has no known model name. "
                        "The API refuses each stem separation.")
    return warnings


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


async def verify_api_key(x_api_key: Optional[str] = Header(None, alias=settings.API_KEY_HEADER)) -> bool:
    """
    Verify API key from header
    
    Args:
        x_api_key: API key from the API_KEY_HEADER header
        
    Returns:
        bool: True if authenticated or auth not required
        
    Raises:
        AuthenticationError: If authentication fails
    """
    # If API key authentication is not required, allow all requests
    if not settings.REQUIRE_API_KEY:
        return True
    
    # Check if API key is provided
    if not x_api_key:
        logger.warning("API key authentication required but no key provided")
        raise AuthenticationError(f"API key required. Provide {settings.API_KEY_HEADER} header.")
    
    # Validate API key against configured keys
    if not is_api_key_valid(x_api_key):
        logger.warning("Invalid API key attempted")
        raise AuthenticationError("Invalid API key")

    logger.debug("API key authenticated")
    return True


async def log_security_event(request: Request, event_type: str, details: dict):
    """
    Log security-related events
    
    Args:
        request: FastAPI request object
        event_type: Type of security event
        details: Additional event details
    """
    security_logger = logging.getLogger("security")
    
    client_ip = getattr(request.client, 'host', 'unknown') if request.client else 'unknown'
    user_agent = request.headers.get("user-agent", "unknown")
    
    security_logger.info(
        "Security event: %s from %s (UA: %s) - %s",
        event_type,
        client_ip,
        user_agent,
        details
    )


async def get_client_identifier(request: Request) -> str:
    """
    Get a client identifier for rate limiting

    Args:
        request: FastAPI request object

    Returns:
        str: Client identifier (IP or hashed API key)
    """
    # If using API key, use a hash of the key as identifier
    api_key = request.headers.get("X-API-Key")
    if api_key and settings.REQUIRE_API_KEY:
        # Use SHA256 hash of the full key for rate limiting
        key_hash = hashlib.sha256(api_key.encode()).hexdigest()[:16]
        return f"api_key:{key_hash}"

    # Fallback to IP address
    client_ip = getattr(request.client, 'host', 'unknown') if request.client else 'unknown'
    return f"ip:{client_ip}"
