/**
 * React component wrapper for RasterLayer
 */
import type { Layer } from '@deck.gl/core';
import { useEffect, useMemo, useRef, useState } from 'react';
import {
  RasterLayerController,
  type RasterLayerConfig,
  type RasterLayerExtensions,
} from './RasterLayerController';
import type { LayerComponentProps } from './types';

export interface RasterLayerProps
  extends LayerComponentProps<RasterLayerConfig> {
  /** Custom extensions for the raster layer */
  extensions?: RasterLayerExtensions;
  /** Base API URL for tile requests */
  baseApiUrl?: string;
  /** Callback when layers are updated */
  onLayersChange?: (layers: Layer[]) => void;
  /** Callback when bounds are determined */
  onBoundsChange?: (bounds: [number, number, number, number]) => void;
  /** Callback when statistics are loaded */
  onStatsChange?: (stats: Record<string, unknown>) => void;
}

/**
 * RasterLayer React component
 *
 * This component manages a raster layer using Deck.GL TileLayer.
 * It handles the lifecycle of the layer controller and provides
 * a React-friendly interface for raster visualization.
 */
export function RasterLayer({
  config,
  extensions = {},
  baseApiUrl,
  onError,
  onLoad,
  onLayersChange,
  onBoundsChange,
  onStatsChange,
}: RasterLayerProps) {
  const controllerRef = useRef<RasterLayerController | null>(null);
  const previousLayersRef = useRef<Layer[]>([]);
  const [resolvedRescale, setResolvedRescale] = useState<
    { min: number; max: number } | undefined
  >(undefined);

  // Normalize base API URL (supports relative paths like '/api/v1')
  const normalizedBaseApiUrl = useMemo(() => {
    const fallback = 'http://localhost:8000/api/v1';
    try {
      return new URL(baseApiUrl || fallback, window.location.origin)
        .toString()
        .replace(/\/+$/, '');
    } catch {
      return baseApiUrl || fallback;
    }
  }, [baseApiUrl]);

  // Initialize controller
  const extensionsRef = useRef(extensions);
  const onErrorRef = useRef(onError);
  const onLoadRef = useRef(onLoad);

  // Update refs when props change
  useEffect(() => {
    extensionsRef.current = extensions;
    onErrorRef.current = onError;
    onLoadRef.current = onLoad;
  });

  useEffect(() => {
    if (!controllerRef.current) {
      controllerRef.current = new RasterLayerController(normalizedBaseApiUrl, {
        ...extensionsRef.current,
        errorHandler: (error, config) => {
          extensionsRef.current.errorHandler?.(error, config);
          onErrorRef.current?.(error);
        },
        loadHandler: config => {
          extensionsRef.current.loadHandler?.(config);
          onLoadRef.current?.();
        },
      });
    }
  }, [normalizedBaseApiUrl]);

  // Create and update layers
  // Merge resolved rescale into the effective config for rendering
  const effectiveConfig = useMemo(() => {
    return {
      ...config,
      rescale: resolvedRescale ?? config.rescale,
    };
  }, [config, resolvedRescale]);

  const layers = useMemo(() => {
    if (!controllerRef.current) return [];

    // Ensure we have a stable rescale before rendering to avoid zoom-time color shifts
    const rescaleToUse = (resolvedRescale ?? config.rescale) as
      | { min?: number; max?: number }
      | undefined;
    const hasStableRescale =
      !!rescaleToUse &&
      rescaleToUse.min != null &&
      rescaleToUse.max != null &&
      !Number.isNaN(rescaleToUse.min) &&
      !Number.isNaN(rescaleToUse.max);

    if (!hasStableRescale) {
      // Skip rendering until rescale is resolved
      return [];
    }

    try {
      const newLayers = controllerRef.current.updateDeckLayers(
        previousLayersRef.current,
        effectiveConfig
      );
      previousLayersRef.current = newLayers;
      return newLayers;
    } catch (error) {
      onError?.(error as Error);
      return [];
    }
  }, [effectiveConfig, onError]);

  // Notify parent of layer changes
  useEffect(() => {
    onLayersChange?.(layers);
  }, [layers, onLayersChange]);

  // Fetch bounds when path changes
  useEffect(() => {
    if (!config.path) return;

    const fetchBounds = async () => {
      try {
        const url =
          `${normalizedBaseApiUrl}/tiles/bounds?` +
          new URLSearchParams({ url: config.path }).toString();
        const response = await fetch(url);

        if (!response.ok)
          throw new Error(
            `Failed to fetch bounds: ${response.status} ${response.statusText}`
          );

        const data = await response.json();
        // Expecting object with {west,south,east,north}
        if (
          typeof data.west === 'number' &&
          typeof data.south === 'number' &&
          typeof data.east === 'number' &&
          typeof data.north === 'number'
        ) {
          onBoundsChange?.([data.west, data.south, data.east, data.north] as [
            number,
            number,
            number,
            number,
          ]);
        }
      } catch (error) {
        console.warn('Failed to fetch raster bounds:', error);
      }
    };

    fetchBounds();
  }, [config.path, normalizedBaseApiUrl, onBoundsChange]);

  // Fetch statistics when path or rescale changes
  useEffect(() => {
    if (!config.path) return;

    const fetchInfo = async () => {
      try {
        const params = new URLSearchParams({ url: config.path });
        const response = await fetch(
          `${normalizedBaseApiUrl}/tiles/info?${params}`
        );

        if (!response.ok)
          throw new Error(
            `Failed to fetch info: ${response.status} ${response.statusText}`
          );

        const info = await response.json();

        // Derive stable rescale using p2/p98 like the notebook
        let vmin: number | undefined;
        let vmax: number | undefined;
        try {
          const stats0 = info?.statistics?.[0] ?? info?.bands?.[0] ?? {};
          const p = stats0.percentiles || stats0.p || {};
          if (typeof p.p2 === 'number' && typeof p.p98 === 'number') {
            vmin = p.p2;
            vmax = p.p98;
          } else if (
            typeof stats0.p2 === 'number' &&
            typeof stats0.p98 === 'number'
          ) {
            vmin = stats0.p2;
            vmax = stats0.p98;
          } else if (
            typeof stats0.min === 'number' &&
            typeof stats0.max === 'number'
          ) {
            vmin = stats0.min;
            vmax = stats0.max;
          }
        } catch {
          // ignore parsing errors
        }

        if (vmin != null && vmax != null) {
          setResolvedRescale({ min: vmin, max: vmax });
        } else {
          setResolvedRescale(undefined);
        }

        const processedStats =
          extensionsRef.current.statsProcessor?.(info) || info;
        onStatsChange?.(processedStats);
      } catch (error) {
        console.warn('Failed to fetch raster info/stats:', error);
      }
    };

    fetchInfo();
  }, [config.path, normalizedBaseApiUrl, extensionsRef, onStatsChange]);

  // Cleanup on unmount
  useEffect(() => {
    return () => {
      controllerRef.current?.cleanup();
    };
  }, []);

  // This component doesn't render anything visible
  return null;
}

export default RasterLayer;
