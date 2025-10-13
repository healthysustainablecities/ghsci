/**
 * Data management hooks for results and indicators
 */
import { useMemo } from 'react';
import {
    useListIndicatorsApiV1IndicatorsGet,
    useListResultsApiV1ResultsGet,
    type ResultItem,
} from '../../../generated/api';
import { getRegionFromResult, sanitizeRegionName } from '../../../utils/regionUtils';

export interface UseResultsDataOptions {
  /** Region to filter results by */
  region?: string;
  /** Job ID to filter results by */
  jobId?: string | null;
  /** Polling interval in milliseconds (default: 60000) */
  refetchInterval?: number;
  /** Whether to refetch in background (default: true) */
  refetchInBackground?: boolean;
}

export interface UseResultsDataReturn {
  /** Filtered and sorted results */
  results: ResultItem[];
  /** All results before filtering */
  allResults: ResultItem[];
  /** Loading state */
  isLoading: boolean;
  /** Error state */
  error: Error | null;
  /** Refetch function */
  refetch: () => void;
}

/**
 * Hook for fetching and filtering results data
 */
export function useResultsData(
  options: UseResultsDataOptions = {}
): UseResultsDataReturn {
  const {
    region,
    jobId,
    refetchInterval = 60000,  // ← Changed from 5000 to 60000 (60s safety net)
    refetchInBackground = true,
  } = options;

  // Fetch results from API with minimal polling (safety net only)
  // SSE events trigger refetch when jobs complete
  const {
    data: resultsResponse,
    isLoading,
    error,
    refetch,
  } = useListResultsApiV1ResultsGet({
    query: {
      refetchInterval,  // 60s safety net
      refetchOnWindowFocus: false,
      refetchOnReconnect: false,
      staleTime: 50000,  // ← Changed from 2000 to 50000
    },
  });

  const allResults = resultsResponse || [];


  // Filter results by region and/or jobId
  const filteredResults = useMemo(() => {
    let filtered = allResults;

    // Filter by jobId if provided
    if (jobId) {
      filtered = filtered.filter((result: ResultItem) => result.job_id === jobId);
    }

    // Filter by region if provided
    if (region) {
      const sanitizedRegion = sanitizeRegionName(region);
      filtered = filtered.filter((result: ResultItem) => {
        const resultRegion = getRegionFromResult(result);
        const sanitizedResultRegion = sanitizeRegionName(resultRegion);
        return sanitizedResultRegion === sanitizedRegion;
      });
    }

    return filtered;
  }, [allResults, region, jobId]);

  // Sort results: newest first
  const sortedResults = useMemo(() => {
    return [...filteredResults].sort((a, b) => {
      const at = a.modifiedAt ? Date.parse(a.modifiedAt) : 0;
      const bt = b.modifiedAt ? Date.parse(b.modifiedAt) : 0;
      return bt - at; // newest first
    });
  }, [filteredResults]);

  return {
    results: sortedResults,
    allResults,
    isLoading,
    error: error as Error | null,
    refetch,
  };
}

export interface UseIndicatorsReturn {
  /** Map of indicator ID to human-readable name */
  indicatorNameById: Map<string, string>;
  /** All indicators data */
  indicators: any[];
  /** Loading state */
  isLoading: boolean;
  /** Error state */
  error: Error | null;
}

/**
 * Hook for fetching indicators data and creating name mapping
 */
export function useIndicators(): UseIndicatorsReturn {
  const indicatorsQuery = useListIndicatorsApiV1IndicatorsGet();

  const indicatorNameById = useMemo(() => {
    const map = new Map<string, string>();
    const list = indicatorsQuery.data || [];

    for (const indicator of list) {
      const ind = indicator as any;
      if (ind.id && ind.name) {
        map.set(ind.id as string, ind.name as string);
      }
    }

    return map;
  }, [indicatorsQuery.data]);

  return {
    indicatorNameById,
    indicators: indicatorsQuery.data || [],
    isLoading: indicatorsQuery.isLoading,
    error: indicatorsQuery.error as Error | null,
  };
}

/**
 * Utility function to extract indicator ID from a file path
 */
export function getIndicatorIdFromPath(path: string): string | null {
  const normalizedPath = path.replace(/\\/g, '/');
  const parts = normalizedPath.split('/');
  const indicatorIndex = parts.findIndex(segment => segment === 'indicators');

  if (indicatorIndex !== -1 && parts[indicatorIndex + 1]) {
    return parts[indicatorIndex + 1];
  }

  return null;
}

export interface SelectedLayer {
  jobId: string;
  result: ResultItem;
}

export interface UseLayerTypeOptions {
  /** File extensions that indicate raster data */
  rasterExtensions?: string[];
  /** File extensions that indicate vector data */
  vectorExtensions?: string[];
}

export interface UseLayerTypeReturn {
  /** Whether the selected layer is a raster */
  isRaster: boolean;
  /** Whether the selected layer is a vector */
  isVector: boolean;
  /** The detected layer type */
  layerType: 'raster' | 'vector' | 'unknown';
}

/**
 * Hook to determine the type of a selected layer based on file extension
 */
export function useLayerType(
  selectedLayer: SelectedLayer | null,
  options: UseLayerTypeOptions = {}
): UseLayerTypeReturn {
  const {
    rasterExtensions = ['.tif', '.tiff', '.png', '.jpg', '.jpeg'],
    vectorExtensions = ['.shp', '.geojson', '.gpkg', '.kml', '.json'],
  } = options;

  const layerType = useMemo(() => {
    if (!selectedLayer) return 'unknown';

    const path = selectedLayer.result.path.toLowerCase();

    if (rasterExtensions.some(ext => path.endsWith(ext))) {
      return 'raster';
    }

    if (vectorExtensions.some(ext => path.endsWith(ext))) {
      return 'vector';
    }

    return 'unknown';
  }, [selectedLayer, rasterExtensions, vectorExtensions]);

  return {
    isRaster: layerType === 'raster',
    isVector: layerType === 'vector',
    layerType: layerType as 'raster' | 'vector' | 'unknown',
  };
}
