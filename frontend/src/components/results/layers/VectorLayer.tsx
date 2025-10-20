/**
 * React component wrapper for VectorLayer
 */
import type { Layer } from '@deck.gl/core';
import { useEffect, useMemo, useRef } from 'react';
import {
    VectorLayerController,
    type VectorLayerConfig,
    type VectorLayerExtensions,
} from './VectorLayerController';
import type { LayerComponentProps } from './types';

export interface VectorLayerProps
  extends LayerComponentProps<VectorLayerConfig> {
  /** Custom extensions for the vector layer */
  extensions?: VectorLayerExtensions;
  /** Base API URL for data requests */
  baseApiUrl?: string;
  /** Callback when layers are updated */
  onLayersChange?: (layers: Layer[]) => void;
  /** Callback when bounds are determined */
  onBoundsChange?: (bounds: [number, number, number, number]) => void;
}

/**
 * VectorLayer React component
 *
 * This component manages a vector layer using Deck.GL MVTLayer or GeoJsonLayer.
 * It handles the lifecycle of the layer controller and provides
 * a React-friendly interface for vector data visualization.
 */
export function VectorLayer({
  config,
  extensions = {},
  baseApiUrl,
  onError,
  onLoad,
  onLayersChange,
  onBoundsChange,
}: VectorLayerProps) {
  const controllerRef = useRef<VectorLayerController | null>(null);
  const previousLayersRef = useRef<Layer[]>([]);

  // Initialize controller
  useEffect(() => {
    if (!controllerRef.current) {
      controllerRef.current = new VectorLayerController(baseApiUrl, {
        ...extensions,
        errorHandler: (error, config) => {
          extensions.errorHandler?.(error, config);
          onError?.(error);
        },
        loadHandler: config => {
          extensions.loadHandler?.(config);
          onLoad?.();
        },
      });
    }
  }, [baseApiUrl, extensions, onError, onLoad]);

  // Create and update layers
  const layers = useMemo(() => {
    if (!controllerRef.current) return [];

    try {
      const newLayers = controllerRef.current.updateDeckLayers(
        previousLayersRef.current,
        config
      );
      previousLayersRef.current = newLayers;
      return newLayers;
    } catch (error) {
      onError?.(error as Error);
      return [];
    }
  }, [config, onError]);

  // Notify parent of layer changes
  useEffect(() => {
    onLayersChange?.(layers);
  }, [layers, onLayersChange]);

  // Fetch bounds when path changes (for GeoJSON layers)
  useEffect(() => {
    if (!config.path || config.format !== 'geojson') return;

    const fetchBounds = async () => {
      try {
        const response = await fetch(
          `${baseApiUrl || 'http://localhost:8000/api/v1'}/vectors/bounds?${
            new URLSearchParams({
              path: config.path,
              crs: config.crs || 'EPSG:4326',
            })}`
        );

        if (!response.ok)
          throw new Error(`Failed to fetch bounds: ${response.statusText}`);

        const data = await response.json();
        if (
          data.bounds &&
          Array.isArray(data.bounds) &&
          data.bounds.length === 4
        ) {
          onBoundsChange?.(data.bounds as [number, number, number, number]);
        }
      } catch (error) {
        console.warn('Failed to fetch vector bounds:', error);
      }
    };

    fetchBounds();
  }, [config.path, config.format, config.crs, baseApiUrl, onBoundsChange]);

  // Cleanup on unmount
  useEffect(() => {
    return () => {
      controllerRef.current?.cleanup();
    };
  }, []);

  // This component doesn't render anything visible
  return null;
}

export default VectorLayer;
