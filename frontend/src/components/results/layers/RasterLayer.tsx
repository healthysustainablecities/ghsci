/**
 * React component wrapper for RasterLayer
 */
import type { Layer } from '@deck.gl/core';
import { useEffect, useMemo, useRef, useState } from 'react';
import { useTileStatistics } from '../../../hooks/useTileMetadata';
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

  // Use React Query for metadata
  const { rescale, bounds, error: metadataError } = useTileStatistics(
    config.path || '',
    normalizedBaseApiUrl
  );

  // Normalize base API URL (use explicit backend port 8000)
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

  // Update resolved rescale when React Query data arrives
  useEffect(() => {
    if (rescale?.min != null && rescale?.max != null) {
      setResolvedRescale(rescale);
    }
  }, [rescale]);

  // Notify bounds when available
  useEffect(() => {
    if (bounds) {
      onBoundsChange?.(bounds);
    }
  }, [bounds, onBoundsChange]);

  // Handle metadata errors
  useEffect(() => {
    if (metadataError) {
      onError?.(metadataError instanceof Error ? metadataError : new Error(String(metadataError)));
    }
  }, [metadataError, onError]);

  // Create and update layers - ALWAYS render, use best-available rescale
  const effectiveConfig = useMemo(() => {
    return {
      ...config,
      rescale: resolvedRescale ?? config.rescale,
    };
  }, [config, resolvedRescale]);

  const layers = useMemo(() => {
    if (!controllerRef.current) return [];

    // ALWAYS create layers (don't gate on hasStableRescale)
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

  // REMOVED: Manual fetch useEffects - now handled by React Query hooks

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
