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
    version: Optional[str] = None,
) -> str:
    """Generate unique cache key from tile parameters.

    Note: Timestamp parameter removed to prevent cache bloat.
    Use 'version' parameter for explicit cache invalidation only.
    """
    # Normalize rescale
    rescale_str = rescale or "auto"

    # Use semantic version instead of timestamp
    version_str = version or "v1"

    # Create deterministic key (no timestamp)
    params = (
        f"{url}|{z}|{x}|{y}|{colormap}|{rescale_str}|{tilesize}|{ext}|{version_str}"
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
