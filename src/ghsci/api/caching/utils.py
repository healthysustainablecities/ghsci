import hashlib
from typing import Optional


def generate_tile_key(
    url: str,
    z: int,
    x: int,
    y: int,
    colormap: str,
    rescale: Optional[str],
    tilesize: int,
    ext: str,
    t: Optional[str] = None,
) -> str:
    """Generate unique cache key from tile parameters."""
    # Normalize rescale
    rescale_str = rescale or "auto"

    # Include timestamp in cache key for cache-busting
    timestamp_str = t or "none"

    # Create deterministic key
    params = (
        f"{url}|{z}|{x}|{y}|{colormap}|{rescale_str}|{tilesize}|{ext}|{timestamp_str}"
    )

    # Use MD5 for compact key (collision risk negligible for tiles)
    return hashlib.md5(params.encode()).hexdigest()


def format_size(bytes_size: int) -> str:
    """Format bytes as human-readable size."""
    for unit in ["B", "KB", "MB", "GB"]:
        if bytes_size < 1024:
            return f"{bytes_size:.1f} {unit}"
        bytes_size /= 1024
    return f"{bytes_size:.1f} TB"
