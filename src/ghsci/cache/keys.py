"""Key building and canonicalization for cache keys."""

import base64
import hashlib
import json
from typing import Any, Dict, Optional

try:
    import xxhash
except ImportError:
    xxhash = None  # type: ignore


def _canonicalize_value(value: Any) -> Any:
    """Canonicalize a value for consistent hashing."""
    if isinstance(value, dict):
        # Sort dict by keys and canonicalize values
        return {k: _canonicalize_value(v) for k, v in sorted(value.items())}
    elif isinstance(value, (list, tuple)):
        # Canonicalize list/tuple elements
        return [_canonicalize_value(v) for v in value]
    elif isinstance(value, float):
        # Round floats to 6-7 decimal places for consistency
        return round(value, 7)
    elif isinstance(value, (int, str, bool, type(None))):
        return value
    else:
        # For other types, convert to string
        return str(value)


def _canonicalize_params(params: Dict[str, Any]) -> Dict[str, Any]:
    """Canonicalize parameters for consistent key generation."""
    return _canonicalize_value(params)


def _hash_data(data: bytes) -> tuple[str, str]:
    """Hash data and return (full_hash, hash32).

    Returns:
        tuple: (full_hash_hex, first_32_chars_of_hash_hex)
    """
    if xxhash is not None:
        # Use xxh3_128 for faster hashing
        full_hash = xxhash.xxh3_128(data).hexdigest()
    else:
        # Fallback to MD5
        full_hash = hashlib.md5(data).hexdigest()

    hash32 = full_hash[:32]  # First 32 hex chars for readability
    return full_hash, hash32


def build_key(
    domain: str,
    params: Optional[Dict[str, Any]] = None,
    version: str = "1",
    subtype: Optional[str] = None,
) -> str:
    """Build a canonical cache key.

    Args:
        domain: Domain name (e.g., 'osmnx_graph', 'overpass', 'population')
        params: Parameters dict to include in key
        version: Version string (default: "1")
        subtype: Optional subtype (e.g., 'nodes', 'edges')

    Returns:
        Cache key in format: domain:subtype:v{version}:{hash32}
    """
    canonical_params = _canonicalize_params(params or {})
    json_str = json.dumps(canonical_params, sort_keys=True, separators=(",", ":"))
    data = json_str.encode("utf-8")

    full_hash, hash32 = _hash_data(data)

    if subtype:
        key = f"{domain}:{subtype}:v{version}:{hash32}"
    else:
        key = f"{domain}:v{version}:{hash32}"

    return key


def build_etag(key: str) -> str:
    """Build ETag from cache key.

    Extracts the full hash from the key and returns Base64 URL-safe encoded ETag.

    Args:
        key: Cache key in format domain:subtype:v{version}:{hash32}

    Returns:
        ETag string: Base64 URL-safe encoded full hash, quoted for RFC 7232 compliance
    """
    # Extract hash32 from key (last part after last colon)
    parts = key.split(":")
    if len(parts) < 2:
        # Fallback: hash the key itself
        data = key.encode("utf-8")
        full_hash, _ = _hash_data(data)
    else:
        # Reconstruct full hash from hash32 (we need to get it from params)
        # Since we only have hash32, we'll hash the key itself for ETag
        # In practice, we should store the full hash, but for now this works
        data = key.encode("utf-8")
        full_hash, _ = _hash_data(data)

    # Base64 URL-safe encode (without padding)
    etag_bytes = bytes.fromhex(full_hash)
    etag_b64 = base64.urlsafe_b64encode(etag_bytes).decode("utf-8").rstrip("=")

    # Return quoted ETag (RFC 7232 compliant)
    return f'"{etag_b64}"'


def build_etag_from_full_hash(full_hash_hex: str) -> str:
    """Build a strong ETag from the full hex hash.

    Args:
        full_hash_hex: Full hash as hexadecimal string (e.g., 128-bit xxhash hexdigest)

    Returns:
        Quoted ETag string using Base64 URL-safe encoding of the full hash (RFC 7232)
    """
    etag_bytes = bytes.fromhex(full_hash_hex)
    etag_b64 = base64.urlsafe_b64encode(etag_bytes).decode("utf-8").rstrip("=")
    return f'"{etag_b64}"'


def build_key_with_full_hash(
    domain: str,
    params: Optional[Dict[str, Any]] = None,
    version: str = "1",
    subtype: Optional[str] = None,
) -> tuple[str, str]:
    """Build cache key and return both key and full hash.

    This is useful when you need both the key and the ETag.

    Returns:
        tuple: (cache_key, full_hash_hex)
    """
    canonical_params = _canonicalize_params(params or {})
    json_str = json.dumps(canonical_params, sort_keys=True, separators=(",", ":"))
    data = json_str.encode("utf-8")

    full_hash, hash32 = _hash_data(data)

    if subtype:
        key = f"{domain}:{subtype}:v{version}:{hash32}"
    else:
        key = f"{domain}:v{version}:{hash32}"

    return key, full_hash
