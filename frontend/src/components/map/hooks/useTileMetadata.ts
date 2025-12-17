/**
 * Tile Metadata Query Hook
 *
 * Centralized React Query hook for tile metadata management
 * following the pattern established in useTasksQuery.ts
 */
import { useQuery } from '@tanstack/react-query';
import { useMemo } from 'react';
import { queryKeys } from '../utils/queryKeys';

export interface TileMetadataResponse {
  bounds: {
    west: number;
    south: number;
    east: number;
    north: number;
  };
  info: {
    crs: string | null;
    // Raster-specific fields (optional)
    width?: number;
    height?: number;
    count?: number;
    dtype?: string | null;
    // Vector-specific fields (optional)
    feature_count?: number;
    geometry_types?: string[];
    attributes?: string[];
    // Common statistics field - can be single stats (raster) or per-attribute stats (vector)
    statistics: {
      min: number;
      max: number;
      p2: number;
      p98: number;
      mean: number;
    } | Record<string, {
      min: number;
      max: number;
      p2: number;
      p98: number;
      mean: number;
    }> | null;
  };
  crs: string | null;
}

/**
 * Hook to fetch combined metadata (bounds + info + statistics) for both raster and vector layers
 * Automatically detects layer type and uses appropriate endpoint
 */
export function useTileMetadata(layerPath: string, baseApiUrl: string = '/api/v1') {
  // Determine if this is a raster or vector layer
  const isRasterLayer = (path: string) => {
    const ext = path.toLowerCase().split('.').pop();
    return ['tif', 'tiff', 'png', 'jpg', 'jpeg'].includes(ext || '');
  };

  const isRaster = isRasterLayer(layerPath);
  const endpoint = isRaster ? 'tiles/metadata' : 'vectors/metadata';
  const paramName = isRaster ? 'url' : 'path';

  return useQuery({
    queryKey: isRaster ? queryKeys.tiles.metadata(layerPath) : queryKeys.vectors.metadata(layerPath),
    queryFn: async (): Promise<TileMetadataResponse> => {
      const url = `${baseApiUrl}/${endpoint}?${new URLSearchParams({
        [paramName]: layerPath,
      })}`;
      const response = await fetch(url);
      if (!response.ok) {
        throw new Error(`Metadata fetch failed: ${response.status}`);
      }
      return response.json();
    },
    staleTime: 60 * 60 * 1000, // 1 hour (metadata rarely changes)
    gcTime: 24 * 60 * 60 * 1000, // 24 hours
    retry: 2,
    retryDelay: (attemptIndex) => Math.min(500 * 2 ** attemptIndex, 3000),
    enabled: !!layerPath, // Only fetch if path is provided
  });
}

/**
 * Hook to get rescale values from layer statistics
 * Works with both raster and vector layers using unified metadata structure
 * Uses p2/p98 percentiles for robust color scaling
 */
export function useTileStatistics(layerPath: string, baseApiUrl?: string) {
  const { data, isLoading, error, isError } = useTileMetadata(layerPath, baseApiUrl);

  const rescale = useMemo(() => {
    if (!data?.info?.statistics) return undefined;

    // Handle both raster (single stats) and vector (per-attribute stats) formats
    let stats;
    if (typeof data.info.statistics === 'object' && !('min' in data.info.statistics)) {
      // Vector format - statistics is an object with attribute names as keys
      const numericStats = Object.values(data.info.statistics).find(s => s && typeof s === 'object' && 'min' in s);
      if (!numericStats) return undefined;
      stats = numericStats;
    } else {
      // Raster format - single stats object
      stats = data.info.statistics;
    }

    return {
      min: stats.p2 ?? stats.min,
      max: stats.p98 ?? stats.max,
    };
  }, [data]);

  const bounds = useMemo(() => {
    if (!data?.bounds) return undefined;
    const b = data.bounds;
    return [[b.west, b.south], [b.east, b.north]] as [[number, number], [number, number]];
  }, [data]);

  return {
    rescale,
    bounds,
    stats: data?.info,
    crs: data?.crs,
    isLoading,
    isError,
    error,
  };
}
