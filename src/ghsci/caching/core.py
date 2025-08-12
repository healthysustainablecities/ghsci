"""
Core caching implementation with type-based format selection.

This module provides the main Cache class and utilities for universal caching
across different data types with optimal format selection.
"""

import hashlib
import json
import logging
import shutil
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)


class Cache:
    """Universal cache with smart defaults and type-based format selection."""
    
    # Supported file extensions for different data types
    SUPPORTED_EXTENSIONS = ['.tif', '.gpkg', '.graphml', '.pkl']
    
    def __init__(
        self, 
        cache_dir: str = "./cache",
        max_age_days: int = 30,
        max_size_gb: float = 5.0,
        auto_cleanup: bool = True,
        compression: bool = True
    ):
        """Initialize cache with smart defaults.
        
        Args:
            cache_dir: Directory for cache files
            max_age_days: Maximum age before files expire
            max_size_gb: Maximum total cache size in GB
            auto_cleanup: Enable automatic cleanup
            compression: Enable compression for pickle files
        """
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(exist_ok=True)
        self.max_age_days = max_age_days
        self.max_size_gb = max_size_gb
        self.auto_cleanup = auto_cleanup
        self.compression = compression
        
        # Auto-cleanup on startup if enabled
        if auto_cleanup:
            self._cleanup_if_needed()
    
    def get(
        self, 
        key: str, 
        loader: Callable[[], Any], 
        max_age_days: Optional[int] = None,
        force_refresh: bool = False
    ) -> Any:
        """Get from cache or load using function.
        
        Args:
            key: Cache key
            loader: Function to load fresh data
            max_age_days: Override default cache age (None = use default)
            force_refresh: Skip cache and force fresh load
            
        Returns:
            Cached or freshly loaded data
        """
        cache_file = self._get_path(key)
        
        # Skip cache if force refresh
        if force_refresh:
            data = loader()
            self._save_with_error_handling(data, cache_file)
            return data
        
        # Try cache first
        valid_cache_file = self._is_valid(cache_file, max_age_days)
        if valid_cache_file:
            try:
                logger.debug(f"Loading from cache: {key}")
                return self._load(valid_cache_file)
            except Exception as e:
                logger.warning(f"Cache load failed for {key}: {e}")
                # Remove corrupted cache file
                try:
                    if valid_cache_file.exists():  # Check exists before removal
                        valid_cache_file.unlink()
                except Exception:
                    pass
        
        # Load fresh data
        logger.debug(f"Loading fresh data: {key}")
        data = loader()
        
        # Save to cache
        self._save_with_error_handling(data, cache_file)
        
        # Auto-cleanup if needed
        if self.auto_cleanup:
            self._cleanup_if_needed()
        
        return data

    def peek(self, key: str, max_age_days: Optional[int] = None) -> Any:
        """Try to load an object from cache without invoking a loader.
        Returns the cached object or None if not found/expired.
        """
        cache_file = self._get_path(key)
        valid = self._is_valid(cache_file, max_age_days)
        if not valid:
            return None
        try:
            return self._load(valid)
        except Exception:
            try:
                if valid.exists():
                    valid.unlink()
            except Exception:
                pass
            return None

    def set(self, key: str, data: Any) -> None:
        """Explicitly save an object to cache, overwriting any existing entry."""
        cache_file = self._get_path(key)
        # Remove previously saved variants to avoid stale duplicates
        try:
            for ext in self.SUPPORTED_EXTENSIONS:
                path = cache_file.with_suffix(ext)
                if path.exists():
                    path.unlink()
        except Exception:
            pass
        self._save_with_error_handling(data, cache_file)
    
    def clear(self, pattern: str = "*") -> Dict[str, Any]:
        """Clear cache files matching pattern.
        
        Args:
            pattern: Glob pattern to match files (default: all files)
            
        Returns:
            Dict with cleanup statistics
        """
        files_removed = 0
        space_freed_mb = 0
        
        try:
            # Match files with any supported extension
            for ext in self.SUPPORTED_EXTENSIONS:
                for file in self.cache_dir.glob(f"{pattern}{ext}"):
                    try:
                        size_mb = file.stat().st_size / (1024 * 1024)
                        file.unlink()
                        files_removed += 1
                        space_freed_mb += size_mb
                    except Exception as e:
                        logger.warning(f"Failed to remove cache file {file}: {e}")
            
            logger.info(f"Cache cleared: {files_removed} files, {space_freed_mb:.2f} MB freed")
            
        except Exception as e:
            logger.error(f"Failed to clear cache: {e}")
        
        return {
            'files_removed': files_removed,
            'space_freed_mb': round(space_freed_mb, 2),
            'pattern': pattern
        }
    
    def reset(self) -> Dict[str, Any]:
        """Reset entire cache directory.
        
        Returns:
            Dict with reset statistics
        """
        stats = {'files_removed': 0, 'space_freed_mb': 0}
        
        try:
            if self.cache_dir.exists():
                # Calculate stats before removal
                for file in self.cache_dir.rglob("*"):
                    if file.is_file():
                        stats['files_removed'] += 1
                        stats['space_freed_mb'] += file.stat().st_size / (1024 * 1024)
                
                # Remove entire directory
                shutil.rmtree(self.cache_dir)
                
                # Recreate empty directory
                self.cache_dir.mkdir(exist_ok=True)
                
                stats['space_freed_mb'] = round(stats['space_freed_mb'], 2)
                logger.info(f"Cache reset: {stats['files_removed']} files, {stats['space_freed_mb']} MB freed")
            
        except Exception as e:
            logger.error(f"Failed to reset cache: {e}")
            stats = {'error': str(e)}
        
        return stats
    
    def info(self) -> Dict[str, Any]:
        """Get cache statistics and information.
        
        Returns:
            Dict with cache statistics
        """
        try:
            # Get all cache files with supported extensions
            files = []
            for ext in self.SUPPORTED_EXTENSIONS:
                files.extend(self.cache_dir.glob(f"*{ext}"))
            
            total_size_mb = sum(f.stat().st_size for f in files) / (1024 * 1024)
            
            # Age distribution
            now = time.time()
            age_buckets = {'< 1 day': 0, '1-7 days': 0, '7-30 days': 0, '> 30 days': 0}
            
            for file in files:
                age_days = (now - file.stat().st_mtime) / (24 * 60 * 60)
                if age_days < 1:
                    age_buckets['< 1 day'] += 1
                elif age_days < 7:
                    age_buckets['1-7 days'] += 1
                elif age_days < 30:
                    age_buckets['7-30 days'] += 1
                else:
                    age_buckets['> 30 days'] += 1
            
            return {
                'cache_dir': str(self.cache_dir),
                'total_files': len(files),
                'total_size_mb': round(total_size_mb, 2),
                'max_size_gb': self.max_size_gb,
                'max_age_days': self.max_age_days,
                'age_distribution': age_buckets,
                'auto_cleanup': self.auto_cleanup,
                'compression': self.compression
            }
            
        except Exception as e:
            logger.error(f"Failed to get cache info: {e}")
            return {
                'cache_dir': str(self.cache_dir),
                'total_files': 0,
                'total_size_mb': 0.0,
                'max_size_gb': self.max_size_gb,
                'max_age_days': self.max_age_days,
                'age_distribution': {'< 1 day': 0, '1-7 days': 0, '7-30 days': 0, '> 30 days': 0},
                'auto_cleanup': self.auto_cleanup,
                'compression': self.compression,
                'error': str(e)
            }
    
    def _get_path(self, key: str) -> Path:
        """Generate cache file path (base path, extension determined by data type)."""
        # Handle very long keys by truncating and adding hash
        if len(key) > 200:  # Filesystem path length limit safety
            import hashlib
            key_hash = hashlib.md5(key.encode()).hexdigest()
            key = f"{key[:150]}_{key_hash}"
        
        return self.cache_dir / key
    
    def _is_valid(self, base_path: Path, max_age_days: Optional[int] = None) -> Optional[Path]:
        """Check if cache is valid and return the actual cache file path.
        
        Args:
            base_path: Base path without extension
            max_age_days: Maximum age in days
            
        Returns:
            Path to valid cache file or None if not found/expired
        """
        # Check for files with any of the supported extensions
        for ext in self.SUPPORTED_EXTENSIONS:
            cache_file = base_path.with_suffix(ext)
            try:
                if cache_file.exists():
                    max_age = max_age_days if max_age_days is not None else self.max_age_days
                    if max_age <= 0:
                        return cache_file
                    
                    # Handle race conditions where file might be deleted between exists() and stat()
                    try:
                        age_seconds = time.time() - cache_file.stat().st_mtime
                        if age_seconds < (max_age * 24 * 60 * 60):
                            return cache_file
                    except (FileNotFoundError, OSError):
                        # File was deleted between exists() and stat()
                        continue
            except (FileNotFoundError, OSError):
                # File system error, skip this extension
                continue
        
        return None
    
    def _load(self, path: Path) -> Any:
        """Load data based on file extension.
        
        Args:
            path: Path to cache file
            
        Returns:
            Loaded data object
        """
        import pickle
        
        # Load based on file extension (simple and predictable)
        if path.suffix == '.tif':
            # GeoTIFF → xarray DataArray
            try:
                import rioxarray
                return rioxarray.open_rasterio(str(path)).squeeze('band', drop=True)
            except Exception as e:
                raise ValueError(f"Failed to load GeoTIFF: {e}")
                
        elif path.suffix == '.gpkg':
            # GeoPackage → GeoPandas GeoDataFrame
            try:
                import geopandas as gpd
                return gpd.read_file(str(path))
            except Exception as e:
                raise ValueError(f"Failed to load GeoPackage: {e}")
                
        elif path.suffix == '.graphml':
            # GraphML → NetworkX Graph (legacy support)
            try:
                import osmnx as ox
                return ox.load_graphml(str(path))
            except Exception as e:
                raise ValueError(f"Failed to load GraphML: {e}")
                
        elif path.suffix == '.pkl':
            # Compressed pickle → Any object
            try:
                import gzip
                with gzip.open(path, 'rb') as f:
                    return pickle.load(f)
            except Exception as e:
                raise ValueError(f"Failed to load pickle: {e}")
        
        else:
            raise ValueError(f"Unsupported cache file format: {path.suffix}")
    
    def _save(self, data: Any, path: Path) -> None:
        """Save data based on object type with proper file extensions.
        
        Args:
            data: Data object to save
            path: Base path (extension will be determined by data type)
        """
        import pickle
        
        # Determine format based on object type and save with appropriate extension
        
        # xarray DataArray → GeoTIFF
        if hasattr(data, 'rio') and hasattr(data, 'values'):  # xarray DataArray with rioxarray
            cache_path = path.with_suffix('.tif')
            try:
                data.rio.to_raster(str(cache_path), compress='lzw')
                # Update the actual path used
                if cache_path != path:
                    path.unlink(missing_ok=True)  # Remove .cache file if created
                return
            except Exception as e:
                # Fallback to pickle if GeoTIFF fails
                logger.debug(f"GeoTIFF save failed, using pickle: {e}")
        
        # GeoPandas GeoDataFrame → GeoPackage  
        elif hasattr(data, 'to_file') and hasattr(data, 'geometry'):
            cache_path = path.with_suffix('.gpkg')
            try:
                data.to_file(str(cache_path), driver="GPKG")
                if cache_path != path:
                    path.unlink(missing_ok=True)
                return
            except Exception as e:
                logger.debug(f"GeoPackage save failed, using pickle: {e}")
        
        # NetworkX Graph → Compressed Pickle (faster than GraphML)
        elif hasattr(data, 'nodes') and hasattr(data, 'edges'):
            cache_path = path.with_suffix('.pkl')
            try:
                import gzip
                with gzip.open(cache_path, 'wb') as f:
                    pickle.dump(data, f)
                if cache_path != path:
                    path.unlink(missing_ok=True)
                return
            except Exception as e:
                logger.debug(f"NetworkX pickle save failed: {e}")
                # Continue to fallback pickle below
        
        # Everything else → Compressed pickle
        cache_path = path.with_suffix('.pkl')
        try:
            import gzip
            with gzip.open(cache_path, 'wb') as f:
                pickle.dump(data, f)
            if cache_path != path:
                path.unlink(missing_ok=True)
        except Exception as e:
            raise ValueError(f"Failed to save data to cache: {e}")
    
    def _save_with_error_handling(self, data: Any, path: Path) -> None:
        """Save with error handling.
        
        Args:
            data: Data to save
            path: Path to save to
        """
        try:
            self._save(data, path)
            logger.debug(f"Saved to cache: {path.name}")
        except Exception as e:
            logger.warning(f"Cache save failed: {e}")
    
    def _cleanup_if_needed(self) -> None:
        """Auto-cleanup cache if size or age limits exceeded."""
        try:
            # Get all cache files with supported extensions
            files = []
            for ext in self.SUPPORTED_EXTENSIONS:
                files.extend(self.cache_dir.glob(f"*{ext}"))
            
            if not files:
                return
            
            # Remove expired files first
            now = time.time()
            expired = 0
            valid_files = []
            
            for file in files:
                age_days = (now - file.stat().st_mtime) / (24 * 60 * 60)
                if age_days > self.max_age_days:
                    try:
                        file.unlink()
                        expired += 1
                    except Exception:
                        pass
                else:
                    valid_files.append(file)
            
            if expired > 0:
                logger.info(f"Auto-cleanup: removed {expired} expired cache files")
            
            # Check total size of remaining files
            if valid_files:
                total_size_gb = sum(f.stat().st_size for f in valid_files) / (1024**3)
                
                if total_size_gb > self.max_size_gb:
                    # Remove oldest files until under size limit
                    valid_files.sort(key=lambda f: f.stat().st_mtime)
                    removed = 0
                    
                    while total_size_gb > self.max_size_gb * 0.8 and valid_files:  # Clean to 80% of limit
                        old_file = valid_files.pop(0)
                        try:
                            size_gb = old_file.stat().st_size / (1024**3)
                            old_file.unlink()
                            total_size_gb -= size_gb
                            removed += 1
                        except Exception:
                            pass
                    
                    if removed > 0:
                        logger.info(f"Auto-cleanup: removed {removed} old cache files for size limit")
                
        except Exception as e:
            logger.warning(f"Auto-cleanup failed: {e}")


def cache_key(**params) -> str:
    """Generate cache key from parameters.
    
    Args:
        **params: Parameters to include in cache key
        
    Returns:
        MD5 hash of parameters (16 characters)
    """
    # Remove None values and sort for consistency
    clean_params = {k: v for k, v in params.items() if v is not None}
    param_str = json.dumps(clean_params, sort_keys=True, default=str)
    return hashlib.md5(param_str.encode()).hexdigest()[:16]


# Global instance with smart defaults
cache = Cache(
    cache_dir="./cache",           # Local cache directory
    max_age_days=30,               # 30 days default expiry
    max_size_gb=5.0,               # 5GB size limit
    auto_cleanup=True,             # Auto-cleanup enabled
    compression=True               # Compress pickle files
)