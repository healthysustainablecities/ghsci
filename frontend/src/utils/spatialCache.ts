/**
 * Spatial Data Cache
 *
 * Intelligent caching system for spatial data with CRS awareness,
 * bounds-based invalidation, and memory management.
 */

import { CRS } from '../constants/app';
import { generateSpatialMetadata, type SpatialMetadata } from './spatial';

// ============================================================================
// Types
// ============================================================================

export interface SpatialCacheEntry<T = unknown> {
  data: T;
  metadata: SpatialMetadata;
  timestamp: number;
  accessCount: number;
  lastAccessed: number;
  size: number;
}

export interface SpatialCacheOptions {
  maxSize: number; // Maximum cache size in bytes
  maxAge: number; // Maximum age in milliseconds
  maxEntries: number; // Maximum number of entries
  enableBoundsCheck: boolean; // Whether to check bounds for cache hits
}

export interface CacheQuery {
  bounds?: {
    minX: number;
    minY: number;
    maxX: number;
    maxY: number;
  };
  crs?: string;
  zoom?: number;
  properties?: string[];
}

// ============================================================================
// Spatial Cache Implementation
// ============================================================================

export class SpatialCache<T = unknown> {
  private cache = new Map<string, SpatialCacheEntry<T>>();
  private options: SpatialCacheOptions;
  private currentSize = 0;

  constructor(options: Partial<SpatialCacheOptions> = {}) {
    this.options = {
      maxSize: 50 * 1024 * 1024, // 50MB
      maxAge: 30 * 60 * 1000, // 30 minutes
      maxEntries: 1000,
      enableBoundsCheck: true,
      ...options,
    };
  }

  /**
   * Set a cache entry
   */
  set(key: string, data: T, metadata: SpatialMetadata): void {
    const entry: SpatialCacheEntry<T> = {
      data,
      metadata,
      timestamp: Date.now(),
      accessCount: 0,
      lastAccessed: Date.now(),
      size: this.calculateSize(data),
    };

    // Remove existing entry if it exists
    this.delete(key);

    // Check if we need to evict entries
    this.evictIfNeeded(entry.size);

    this.cache.set(key, entry);
    this.currentSize += entry.size;
  }

  /**
   * Get a cache entry
   */
  get(key: string, query?: CacheQuery): T | null {
    const entry = this.cache.get(key);
    if (!entry) return null;

    // Check if entry is expired
    if (this.isExpired(entry)) {
      this.delete(key);
      return null;
    }

    // Check bounds if enabled and query provided
    if (this.options.enableBoundsCheck && query?.bounds) {
      if (!this.boundsIntersect(entry.metadata.bounds, query.bounds)) {
        return null;
      }
    }

    // Update access statistics
    entry.accessCount++;
    entry.lastAccessed = Date.now();

    return entry.data;
  }

  /**
   * Check if a key exists in cache
   */
  has(key: string): boolean {
    const entry = this.cache.get(key);
    if (!entry) return false;

    if (this.isExpired(entry)) {
      this.delete(key);
      return false;
    }

    return true;
  }

  /**
   * Delete a cache entry
   */
  delete(key: string): boolean {
    const entry = this.cache.get(key);
    if (!entry) return false;

    this.cache.delete(key);
    this.currentSize -= entry.size;
    return true;
  }

  /**
   * Clear all cache entries
   */
  clear(): void {
    this.cache.clear();
    this.currentSize = 0;
  }

  /**
   * Get cache statistics
   */
  getStats(): {
    size: number;
    entries: number;
    maxSize: number;
    maxEntries: number;
    hitRate: number;
  } {
    const totalAccesses = Array.from(this.cache.values()).reduce(
      (sum, entry) => sum + entry.accessCount,
      0
    );
    const totalHits = Array.from(this.cache.values()).reduce(
      (sum, entry) => sum + Math.max(0, entry.accessCount - 1),
      0
    );

    return {
      size: this.currentSize,
      entries: this.cache.size,
      maxSize: this.options.maxSize,
      maxEntries: this.options.maxEntries,
      hitRate: totalAccesses > 0 ? totalHits / totalAccesses : 0,
    };
  }

  /**
   * Get all cache keys
   */
  keys(): string[] {
    return Array.from(this.cache.keys());
  }

  /**
   * Get cache entries by bounds
   */
  getByBounds(bounds: {
    minX: number;
    minY: number;
    maxX: number;
    maxY: number;
  }): Array<{ key: string; data: T; metadata: SpatialMetadata }> {
    const results: Array<{ key: string; data: T; metadata: SpatialMetadata }> = [];

    for (const [key, entry] of this.cache.entries()) {
      if (this.isExpired(entry)) {
        this.delete(key);
        continue;
      }

      if (this.boundsIntersect(entry.metadata.bounds, bounds)) {
        results.push({
          key,
          data: entry.data,
          metadata: entry.metadata,
        });
      }
    }

    return results;
  }

  /**
   * Invalidate entries by bounds
   */
  invalidateByBounds(bounds: {
    minX: number;
    minY: number;
    maxX: number;
    maxY: number;
  }): number {
    let invalidated = 0;

    for (const [key, entry] of this.cache.entries()) {
      if (this.boundsIntersect(entry.metadata.bounds, bounds)) {
        this.delete(key);
        invalidated++;
      }
    }

    return invalidated;
  }

  /**
   * Invalidate entries by CRS
   */
  invalidateByCRS(crs: string): number {
    let invalidated = 0;

    for (const [key, entry] of this.cache.entries()) {
      if (entry.metadata.crs === crs) {
        this.delete(key);
        invalidated++;
      }
    }

    return invalidated;
  }

  // ============================================================================
  // Private Methods
  // ============================================================================

  private isExpired(entry: SpatialCacheEntry<T>): boolean {
    return Date.now() - entry.timestamp > this.options.maxAge;
  }

  private calculateSize(data: T): number {
    // Rough estimation of data size
    try {
      return JSON.stringify(data).length * 2; // 2 bytes per character
    } catch {
      return 1024; // Default size if serialization fails
    }
  }

  private evictIfNeeded(newEntrySize: number): void {
    // Check if we need to evict entries
    while (
      (this.currentSize + newEntrySize > this.options.maxSize ||
        this.cache.size >= this.options.maxEntries) &&
      this.cache.size > 0
    ) {
      this.evictLeastRecentlyUsed();
    }
  }

  private evictLeastRecentlyUsed(): void {
    let oldestKey = '';
    let oldestTime = Infinity;

    for (const [key, entry] of this.cache.entries()) {
      if (entry.lastAccessed < oldestTime) {
        oldestTime = entry.lastAccessed;
        oldestKey = key;
      }
    }

    if (oldestKey) {
      this.delete(oldestKey);
    }
  }

  private boundsIntersect(
    bounds1: { minX: number; minY: number; maxX: number; maxY: number },
    bounds2: { minX: number; minY: number; maxX: number; maxY: number }
  ): boolean {
    return !(
      bounds1.maxX < bounds2.minX ||
      bounds1.minX > bounds2.maxX ||
      bounds1.maxY < bounds2.minY ||
      bounds1.minY > bounds2.maxY
    );
  }
}

// ============================================================================
// Global Spatial Cache Instance
// ============================================================================

export const spatialCache = new SpatialCache({
  maxSize: 100 * 1024 * 1024, // 100MB
  maxAge: 60 * 60 * 1000, // 1 hour
  maxEntries: 5000,
  enableBoundsCheck: true,
});

// ============================================================================
// Cache Utilities
// ============================================================================

/**
 * Generate cache key for spatial data
 */
export function generateSpatialCacheKey(
  dataType: string,
  bounds: { minX: number; minY: number; maxX: number; maxY: number },
  crs: string = CRS.WGS84,
  zoom?: number
): string {
  const boundsStr = `${bounds.minX.toFixed(6)},${bounds.minY.toFixed(6)},${bounds.maxX.toFixed(6)},${bounds.maxY.toFixed(6)}`;
  const zoomStr = zoom !== undefined ? `_z${zoom}` : '';
  return `${dataType}_${crs}_${boundsStr}${zoomStr}`;
}

/**
 * Cache GeoJSON data with automatic metadata generation
 */
export function cacheGeoJSONData(
  key: string,
  data: GeoJSON.FeatureCollection,
  crs: string = CRS.WGS84
): void {
  const metadata = generateSpatialMetadata(data, crs);
  spatialCache.set(key, data, metadata);
}

/**
 * Get cached GeoJSON data
 */
export function getCachedGeoJSONData(
  key: string,
  query?: CacheQuery
): GeoJSON.FeatureCollection | null {
  return spatialCache.get(key, query) as GeoJSON.FeatureCollection | null;
}

/**
 * Invalidate cache for a specific area
 */
export function invalidateCacheForArea(bounds: {
  minX: number;
  minY: number;
  maxX: number;
  maxY: number;
}): number {
  return spatialCache.invalidateByBounds(bounds);
}

/**
 * Clear all spatial cache
 */
export function clearSpatialCache(): void {
  spatialCache.clear();
}
