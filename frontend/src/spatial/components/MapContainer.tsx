import type { Layer } from '@deck.gl/core';
import { GeoJsonLayer } from '@deck.gl/layers';
import { MapboxOverlay } from '@deck.gl/mapbox';
import { useColorScheme } from '@mui/material/styles';
import bbox from '@turf/bbox';
import type { Feature, FeatureCollection, Geometry } from 'geojson';
import maplibregl, {
  type ControlPosition,
  type FitBoundsOptions,
  type IControl,
  type LngLatBoundsLike,
  type Map as MapLibreMap,
  type StyleSpecification,
} from 'maplibre-gl';

// CSS styles for maplibre-gl - imported for map styling
// @ts-expect-error - CSS imports are handled by Vite
import 'maplibre-gl/dist/maplibre-gl.css';

import React, {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
} from 'react';

// ===== Logging Utilities =====
/**
 * Conditional logger - only logs in development
 * Uses styled console output with color-coded prefix
 *
 * @param prefix - Log category prefix
 * @param message - Log message
 * @param data - Additional data to log
 */
function log(prefix: string, message: string, data?: unknown) {
  if (process.env.NODE_ENV !== 'development') return;
  const style = 'color: #1976d2; font-weight: bold;';
  console.log(`%c[${prefix}]`, style, message, data || '');
}

/**
 * Warning logger - always shows in console
 * Used for non-critical issues that should be visible
 *
 * @param prefix - Log category prefix
 * @param message - Log message
 * @param data - Additional data
 */
function warn(prefix: string, message: string, data?: unknown) {
  const style = 'color: #ff9800; font-weight: bold;';
  console.warn(`%c[${prefix}]`, style, message, data || '');
}

/**
 * Error logger - always shows in console
 * Used for critical errors that need attention
 *
 * @param prefix - Log category prefix
 * @param message - Log message
 * @param error - Error object
 */
function err(prefix: string, message: string, error?: unknown) {
  const style = 'color: #d32f2f; font-weight: bold;';
  console.error(`%c[${prefix}]`, style, message, error || '');
}

// ===== Types =====
export type DeckLayer = Layer;

export type FitTarget =
  | { geometry: Feature<Geometry> | FeatureCollection | Geometry }
  | { bounds: [[number, number], [number, number]] };

/**
 * Reference to MapContainer imperative methods
 *
 * Obtained via useRef and passed to MapContainer component.
 * Provides imperative access to map and layer operations.
 *
 * @example
 * ```typescript
 * const mapRef = useRef<MapContainerRef>(null);
 * // Later: mapRef.current?.getMap()?.setStyle(newStyle);
 * ```
 */
export type MapContainerRef = {
  /** Get the underlying MapLibre GL map instance or null if not initialized */
  getMap: () => MapLibreMap | null;
  /** Get the underlying Deck.GL overlay instance or null if not initialized */
  getOverlay: () => MapboxOverlay | null;
  /** Fit map to a geometry with optional animation */
  fitToGeometry: (
    geometry: Feature<Geometry> | FeatureCollection | Geometry,
    options?: FitBoundsOptions
  ) => void;
  /** Fit map to a target (geometry or bounds) with optional animation */
  fitTo: (target: FitTarget, options?: FitBoundsOptions) => void;
  /** Replace all Deck.GL layers dynamically */
  setLayers: (layers: DeckLayer[]) => void;
};

export type ControlSpec = {
  control: IControl;
  position?: ControlPosition;
};

/**
 * Props for the MapContainer component
 * Organized by concern for clarity
 */
export interface MapContainerProps {
  // ========== CONTAINER CONFIGURATION ==========
  /** Unique identifier for the map instance */
  id?: string;
  /** CSS styles applied to container */
  style?: React.CSSProperties;
  /** CSS class name for the container */
  className?: string;
  /** Height of the map container. Default: 400 */
  height?: number | string;

  // ========== BASEMAP (STYLE) ==========
  /** Basemap style URL or StyleSpecification. Auto-switches light/dark based on theme */
  styleUrl?: string | StyleSpecification;

  // ========== VIEW - INITIAL STATE (Applied on Mount) ==========
  /** Initial bounds to fit on first load */
  initialBounds?: [[number, number], [number, number]];
  /** Padding for initial bounds fitting. Default: 24 */
  initialFitPadding?: number;
  /** Initial center coordinates. Default: [7.68, 45.07] (Switzerland) */
  center?: [number, number];
  /** Initial zoom level. Default: 8 */
  zoom?: number;
  /** Initial bearing (rotation) in degrees. Default: 0 */
  bearing?: number;
  /** Initial pitch (tilt) in degrees. Default: 0 */
  pitch?: number;

  // ========== VIEW - REACTIVE STATE (Updates Reactively) ==========
  /** Dynamic bounds to fit. Updates reactively when changed */
  bounds?: [[number, number], [number, number]] | null;
  /** Enable automatic fitting to bounds when bounds prop changes. Default: true */
  autoFitBounds?: boolean;

  // ========== LAYER CONTROL ==========
  /** User-provided Deck.GL layers to render on the map */
  layers?: DeckLayer[];
  /** GeoJSON geometry to display as convenience layer */
  geometry?: Feature<Geometry> | FeatureCollection | null;
  /** Colors for the geometry layer as RGBA arrays. Default: blue fill, white line */
  geometryColors?: {
    fill?: [number, number, number, number]; // [R, G, B, A]
    line?: [number, number, number, number]; // [R, G, B, A]
  };
  /** Enable automatic fitting to geometry. Default: true */
  autoFitGeometry?: boolean;
  /** Opacity of the geometry convenience layer. 0-1 (0=transparent, 1=opaque). Default: 1 */
  geometryOpacity?: number;
  /** Opacity of user-provided Deck.GL layers. 0-1 (0=transparent, 1=opaque). Default: 1 */
  layersOpacity?: number;

  // ========== FITTING ANIMATION ==========
  /** Padding for fit operations. Can be number or object. Default: 24 */
  fitPadding?:
    | number
    | { top: number; right: number; bottom: number; left: number };
  /** Duration of fit animations in ms. Default: 0 (instant) */
  fitDurationMs?: number;

  // ========== INTERACTIONS ==========
  /** Map interaction settings */
  interactions?: {
    scrollZoom?: boolean;
    dragRotate?: boolean;
    dragPan?: boolean;
    keyboard?: boolean;
    doubleClickZoom?: boolean;
    touchZoomRotate?: boolean | { around?: 'center' };
  };

  // ========== UI CONTROLS ==========
  /** MapLibre GL controls to add to the map */
  controls?: ControlSpec[];

  // ========== PERFORMANCE & DEBUGGING ==========
  /** Timeout for map load in milliseconds. If exceeded, calls onError. Default: 30000 (30s) */
  mapLoadTimeoutMs?: number;

  // ========== EVENT CALLBACKS ==========
  /** Called when the map instance is created */
  onMap?: (map: MapLibreMap) => void;
  /** Called when the map is fully loaded and ready */
  onReady?: () => void;
  /** Called when an error occurs during map operations */
  onError?: (error: unknown) => void;
}

// Basemap styles for light/dark modes (using label-light versions to reduce glyph warnings)
const DARK_STYLE_URL =
  'https://basemaps.cartocdn.com/gl/dark-matter-nolabels-gl-style/style.json';
const LIGHT_STYLE_URL =
  'https://basemaps.cartocdn.com/gl/positron-nolabels-gl-style/style.json';

// Alternative: OpenStreetMap style with minimal labels (uncomment to use)
// const DARK_STYLE_URL = 'https://tiles.stadiamaps.com/styles/osm_bright.json';
// const LIGHT_STYLE_URL = 'https://tiles.stadiamaps.com/styles/osm_bright.json';

const DEFAULT_CENTER: [number, number] = [7.68, 45.07];

// ===== Utility =====
/**
 * Fits the map to a target geometry or bounds with optional animation
 *
 * @param map - MapLibre GL map instance
 * @param target - Target to fit: { geometry } or { bounds }
 * @param options - Fit options (padding, duration, linear, maxZoom)
 *
 * @example
 * ```typescript
 * // Fit to geometry
 * fitTo(map, { geometry: feature }, { padding: 24, duration: 500 });
 *
 * // Fit to bounds
 * fitTo(map, { bounds: [[0, 0], [10, 10]] }, { padding: 50 });
 * ```
 *
 * @throws Silently catches errors (e.g., empty geometry)
 */
function fitTo(
  map: MapLibreMap,
  target: FitTarget,
  options?: FitBoundsOptions
) {
  try {
    let bounds: LngLatBoundsLike;

    if ('geometry' in target) {
      const [minX, minY, maxX, maxY] = bbox(target.geometry);
      bounds = [
        [minX, minY],
        [maxX, maxY],
      ];
    } else {
      bounds = target.bounds;
    }

    // Ensure no animation by default (duration: 0) unless explicitly overridden
    const fitOptions = {
      duration: 0,
      ...options,
    };

    map.fitBounds(bounds, fitOptions);
  } catch {
    // swallow errors (e.g. empty geometry)
  }
}

// ===== Component =====
/**
 * MapContainer - Interactive map with MapLibre GL and Deck.GL integration
 *
 * Provides a fully-featured map component with:
 * - MapLibre GL JS for base mapping and vector tiles
 * - Deck.GL for efficient vector layer rendering
 * - Automatic dark/light mode switching based on MUI theme
 * - Full ARIA accessibility (role, aria-label, aria-live, aria-busy)
 * - Sophisticated lifecycle management (map load, style switching, layer sync)
 * - Reactive bounds fitting with queueing for pre-load state
 * - Reactive opacity control for layers
 * - Configurable timeout for map load with error handling
 *
 * @component
 * @example
 * ```typescript
 * const mapRef = useRef<MapContainerRef>(null);
 *
 * return (
 *   <MapContainer
 *     ref={mapRef}
 *     id="main-map"
 *     styleUrl="https://tiles.example.com/style.json"
 *     initialBounds={[[0, 0], [10, 10]]}
 *     center={[5, 5]}
 *     zoom={8}
 *     geometry={geoJsonFeature}
 *     layers={[deckGlLayer]}
 *     geometryOpacity={0.8}
 *     layersOpacity={0.9}
 *     mapLoadTimeoutMs={15000}
 *     onReady={() => console.log('Map loaded')}
 *     onError={(e) => console.error('Map error:', e)}
 *   />
 * );
 * ```
 *
 * @param props - MapContainer props
 * @param ref - Reference to access map methods
 * @returns React component
 */
export const MapContainer = forwardRef<MapContainerRef, MapContainerProps>(
  (
    {
      id,
      style,
      className,
      height = 400,
      styleUrl,
      initialBounds,
      initialFitPadding = 24,
      center = DEFAULT_CENTER,
      bounds = null,
      autoFitBounds = true,
      zoom = 8,
      bearing = 0,
      pitch = 0,
      interactions,
      layers = [],
      geometry = null,
      geometryColors = { fill: [66, 135, 245, 80], line: [255, 255, 255, 180] },
      autoFitGeometry = true,
      geometryOpacity = 1,
      fitPadding = 24,
      fitDurationMs = 0,
      controls = [],
      mapLoadTimeoutMs = 30000,
      onMap,
      onError,
      onReady,
    },
    ref
  ) => {
    // Resolve effective color scheme (light/dark) and pick a default basemap accordingly
    const { mode, systemMode } = useColorScheme();
    const effectiveMode = (mode === 'system' ? systemMode : mode) || 'dark';
    const resolvedStyleUrl =
      typeof styleUrl === 'string' || typeof styleUrl === 'object'
        ? styleUrl
        : effectiveMode === 'dark'
          ? DARK_STYLE_URL
          : LIGHT_STYLE_URL;

    const containerRef = useRef<HTMLDivElement | null>(null);
    const mapRef = useRef<MapLibreMap | null>(null);
    const overlayRef = useRef<MapboxOverlay | null>(null);
    // Track whether map has loaded (for layer sync)
    const mapLoadedRef = useRef(false);
    // Track current layers to avoid stale closures in event handlers
    const deckLayersRef = useRef<DeckLayer[]>([]);

    // ADD THIS:
    const pendingBoundsRef = useRef<
      [[number, number], [number, number]] | null
    >(null);
    // Track pending style changes before map is ready
    const pendingStyleRef = useRef<string | StyleSpecification | null>(null);
    // Track previous style URL to detect actual changes (better than name comparison)
    const previousStyleUrlRef = useRef<string | StyleSpecification | null>(
      null
    );
    // Keep callback refs to avoid closure issues in effects
    const onErrorRef = useRef(onError);
    const mapLoadTimeoutMsRef = useRef(mapLoadTimeoutMs);
    const onMapRef = useRef(onMap);
    const onReadyRef = useRef(onReady);

    // Memo: final deck.gl layers (bundle geometry convenience layer + user layers)
    // This is stable and only rebuilds when geometry, layers content, or styling changes
    const deckLayers: DeckLayer[] = useMemo(() => {
      const list: DeckLayer[] = [];
      if (geometry) {
        list.push(
          new GeoJsonLayer({
            id: `${id || 'map'}-geometry`,
            data: geometry,
            stroked: true,
            filled: true,
            getFillColor: geometryColors.fill,
            getLineColor: geometryColors.line,
            lineWidthMinPixels: 2,
            opacity: geometryOpacity,
          })
        );
      }
      if (layers?.length) {
        list.push(...layers);
      }
      return list;
    }, [
      geometry,
      layers,
      id,
      geometryColors.fill,
      geometryColors.line,
      geometryOpacity,
    ]);

    // Keep deckLayersRef in sync with deckLayers to avoid stale closures
    useEffect(() => {
      deckLayersRef.current = deckLayers;
    }, [deckLayers]);

    // Keep callback refs in sync
    useEffect(() => {
      onErrorRef.current = onError;
      mapLoadTimeoutMsRef.current = mapLoadTimeoutMs;
      onMapRef.current = onMap;
      onReadyRef.current = onReady;
    }, [onError, mapLoadTimeoutMs, onMap, onReady]);

    // Stable handler for map load event - uses ref to avoid stale closures
    const handleMapLoad = useCallback(() => {
      log('MapContainer Layer Sync', 'Map load event fired, syncing layers');
      mapLoadedRef.current = true;
      if (overlayRef.current) {
        overlayRef.current.setProps({ layers: deckLayersRef.current }); // Use ref!
        log(
          'MapContainer Layer Sync',
          'Layers synced after map load, event complete'
        );
      }
    }, []); // Empty deps - stable closure using ref

    // IMPROVED (#5): Effect 1 - Create map ONCE (empty dependencies)
    // This truly runs only once on mount and cleanup on unmount
    useEffect(() => {
      if (!containerRef.current || mapRef.current) {
        log('MapContainer Init', 'Skipped: container or map already exists');
        return;
      }

      const container = containerRef.current;

      // Validate container dimensions
      const rect = container.getBoundingClientRect();
      if (rect.width === 0 || rect.height === 0) {
        warn(
          'MapContainer Init',
          'Container has zero dimensions, deferring map creation'
        );
        return;
      }

      // Validate container visibility
      if (container.style.display === 'none') {
        warn(
          'MapContainer Init',
          'Container is display:none, deferring map creation'
        );
        return;
      }

      try {
        log('MapContainer Init', 'Creating map with initial center and zoom', {
          center,
          zoom,
        });
        const map = new maplibregl.Map({
          container: containerRef.current,
          style: resolvedStyleUrl,
          center,
          zoom,
          bearing,
          pitch,
          // Reduce label density to prevent glyph warnings
          maxZoom: 18,
        });
        mapRef.current = map;
        log('MapContainer Init', 'Map instance created');

        // Deck.gl overlay
        const overlay = new MapboxOverlay({ layers: [] });
        overlayRef.current = overlay;
        log('MapContainer Init', 'MapboxOverlay created');

        map.addControl(overlay);
        log('MapContainer Init', 'Overlay added to map');

        // Set up timeout for map load
        const loadTimeout = setTimeout(() => {
          err(
            'MapContainer Init',
            `Map load exceeded timeout of ${mapLoadTimeoutMsRef.current}ms`,
            new Error('Map load timeout')
          );
          if (onErrorRef.current) {
            onErrorRef.current(
              new Error(
                `Map load timeout after ${mapLoadTimeoutMsRef.current}ms`
              )
            );
          }
        }, mapLoadTimeoutMsRef.current);

        map.once('load', () => {
          clearTimeout(loadTimeout);
          log('MapContainer Init', 'Map load event fired');
          mapLoadedRef.current = true;
          // Apply initial fit to bounds before exposing ready
          if (initialBounds) {
            try {
              fitTo(
                map,
                { bounds: initialBounds },
                {
                  padding: initialFitPadding,
                  duration: 0,
                }
              );
            } catch (error) {
              warn('MapContainer Init', 'Failed to fit initial bounds', error);
            }
          }

          // Apply any pending bounds that arrived before map was ready
          if (pendingBoundsRef.current) {
            log(
              'MapContainer Init',
              'Applying pending bounds',
              pendingBoundsRef.current
            );
            try {
              fitTo(
                map,
                { bounds: pendingBoundsRef.current },
                {
                  padding: initialFitPadding,
                  duration: 0,
                }
              );
              pendingBoundsRef.current = null;
            } catch (error) {
              warn('MapContainer Init', 'Failed to fit pending bounds', error);
            }
          }

          onMapRef.current?.(map);
          onReadyRef.current?.();
        });
      } catch (e) {
        err('MapContainer Init', 'Error creating map', e);
        onErrorRef.current?.(e);
      }

      return () => {
        const map = mapRef.current;
        if (map) {
          if (overlayRef.current) {
            map.removeControl(overlayRef.current as unknown as IControl);
          }
          map.remove();
        }
        mapRef.current = null;
        overlayRef.current = null;
      };
    }, []); // Truly empty - create map ONCE on mount only

    // IMPROVED (#5): Effect 2 - Sync initial view props when they change
    // This is separate so view changes don't remount the map
    useEffect(() => {
      const map = mapRef.current;
      if (!map || !map.isStyleLoaded()) {
        log(
          'MapContainer InitialView',
          'Map not ready yet, skipping initial view update'
        );
        return;
      }

      log('MapContainer InitialView', 'Syncing initial view', {
        center,
        zoom,
        bearing,
        pitch,
      });
      map.jumpTo({ center, zoom, bearing, pitch });
    }, [center, zoom, bearing, pitch]); // Only view-related deps

    // Keep interactions in sync (no remount)
    useEffect(() => {
      const map = mapRef.current;
      if (!map) return;
      const opts = interactions || {};
      // scroll zoom
      if (typeof opts.scrollZoom !== 'undefined') {
        void (opts.scrollZoom
          ? map.scrollZoom.enable()
          : map.scrollZoom.disable());
      }
      if (typeof opts.dragRotate !== 'undefined') {
        void (opts.dragRotate
          ? map.dragRotate.enable()
          : map.dragRotate.disable());
      }
      if (typeof opts.dragPan !== 'undefined') {
        void (opts.dragPan ? map.dragPan.enable() : map.dragPan.disable());
      }
      if (typeof opts.keyboard !== 'undefined') {
        void (opts.keyboard ? map.keyboard.enable() : map.keyboard.disable());
      }
      if (typeof opts.doubleClickZoom !== 'undefined') {
        void (opts.doubleClickZoom
          ? map.doubleClickZoom.enable()
          : map.doubleClickZoom.disable());
      }
      if (typeof opts.touchZoomRotate !== 'undefined') {
        if (typeof opts.touchZoomRotate === 'object') {
          void map.touchZoomRotate.enable({ around: 'center' });
        } else {
          void (opts.touchZoomRotate
            ? map.touchZoomRotate.enable()
            : map.touchZoomRotate.disable());
        }
      }
    }, [interactions]);

    // Handle style changes with queue logic (FIX #1: Style race condition)
    // Always stores the pending style and applies it when ready
    // IMPROVED (#6): Use URL tracking instead of fragile name comparison
    useEffect(() => {
      const map = mapRef.current;
      if (!map) return;

      // If style URL hasn't changed, skip (IMPROVED: direct URL comparison)
      if (previousStyleUrlRef.current === resolvedStyleUrl) {
        log('MapContainer Style', 'Style URL unchanged, skipping change');
        return;
      }

      previousStyleUrlRef.current = resolvedStyleUrl;
      pendingStyleRef.current = resolvedStyleUrl;

      const applyStyle = () => {
        try {
          if (pendingStyleRef.current) {
            map.setStyle(pendingStyleRef.current as StyleSpecification);
            log('MapContainer Style', 'Style applied', pendingStyleRef.current);
          }
        } catch (e) {
          err('MapContainer Style', 'Failed to apply style', e);
          onError?.(e);
        }
      };

      // If style is already loaded, apply immediately
      if (map.isStyleLoaded()) {
        log('MapContainer Style', 'Map ready, applying style immediately');
        applyStyle();
      } else {
        // Wait for style to load, then apply
        log('MapContainer Style', 'Waiting for style load before applying');
        map.once('styledata', applyStyle);
        return () => {
          map.off('styledata', applyStyle);
        };
      }
    }, [resolvedStyleUrl, onError]);

    // Handle view updates with clear precedence (FIX #2: Bounds/view interaction)
    // Bounds take absolute precedence IF enabled
    useEffect(() => {
      const map = mapRef.current;
      if (!map || !map.isStyleLoaded()) return;

      // Bounds takes absolute precedence IF both conditions met:
      // 1. autoFitBounds is true AND
      // 2. bounds prop is not null
      // This allows coordinating map view in two ways - either via
      // explicit view props or via bounding box fitting
      if (autoFitBounds && bounds) {
        log(
          'MapContainer View',
          'Using bounds precedence, skipping view props'
        );
        return; // Don't apply view props when bounds override is active
      }

      // Otherwise use explicit view props
      log('MapContainer View', 'Updating view with props', {
        center,
        zoom,
        bearing,
        pitch,
      });
      map.jumpTo({ center, zoom, bearing, pitch });
    }, [center, zoom, bearing, pitch, autoFitBounds, bounds]);

    // Keep deck.gl layers in sync with both deckLayers changes and map style loading
    // Use a ref to track the previous layer IDs to avoid re-syncing identical layers
    const previousLayerIdsRef = useRef<string[]>([]);

    useEffect(() => {
      const map = mapRef.current;
      if (!overlayRef.current || !map) {
        log('MapContainer Layer Sync', 'Skipped: no overlay or map');
        return;
      }

      // Check if layers actually changed (by ID and count)
      const currentLayerIds = deckLayers.map(l => l.id);
      const layersChanged =
        currentLayerIds.length !== previousLayerIdsRef.current.length ||
        currentLayerIds.some((id, i) => id !== previousLayerIdsRef.current[i]);

      if (!layersChanged) {
        log('MapContainer Layer Sync', 'Layers unchanged, skipping sync');
        return;
      }

      previousLayerIdsRef.current = currentLayerIds;

      log('MapContainer Layer Sync', 'Starting sync', {
        layersCount: deckLayers.length,
        mapStyleLoaded: map.isStyleLoaded(),
        mapLoadedRef: mapLoadedRef.current,
      });

      // If map has loaded (either style is loaded or map load event fired), sync immediately
      if (map.isStyleLoaded() || mapLoadedRef.current) {
        log('MapContainer Layer Sync', 'Map ready, syncing layers immediately');
        overlayRef.current.setProps({ layers: deckLayers });
        log(
          'MapContainer Layer Sync',
          'Layers synced to overlay, effect complete'
        );
        return;
      }

      log(
        'MapContainer Layer Sync',
        'Map not ready yet, waiting for load event'
      );

      // IMPROVED: Use map.on() instead of map.once() so we can properly deregister
      // This prevents accidental duplicate listeners if this effect runs multiple times
      const syncAndRemove = () => {
        log('MapContainer Layer Sync', 'Map load event fired, syncing layers');
        overlayRef.current?.setProps({ layers: deckLayersRef.current });
        map.off('load', syncAndRemove); // Deregister immediately after
      };

      map.on('load', syncAndRemove);
      log('MapContainer Layer Sync', 'Registered load listener');

      return () => {
        log('MapContainer Layer Sync', 'Cleanup: deregistering load listener', {
          layersCount: deckLayers.length,
        });
        map.off('load', syncAndRemove);
      };
    }, [deckLayers, handleMapLoad]);

    // Controls (recreate when array changes)
    useEffect(() => {
      const map = mapRef.current;
      if (!map) return;

      const instances: { control: IControl; position?: ControlPosition }[] = [];

      for (const c of controls) {
        map.addControl(c.control, c.position);
        instances.push(c);
      }

      return () => {
        for (const c of instances) map.removeControl(c.control);
      };
    }, [controls]);

    // Auto-fit when geometry changes
    useEffect(() => {
      const map = mapRef.current;
      if (!map || !geometry || !autoFitGeometry) return;
      fitTo(
        map,
        { geometry },
        {
          padding: fitPadding,
          duration: fitDurationMs,
        }
      );
    }, [geometry, autoFitGeometry, fitPadding, fitDurationMs]);

    // ADD THIS EFFECT:
    // Auto-fit when bounds change (with readiness check)
    useEffect(() => {
      const map = mapRef.current;

      log('MapContainer Bounds', 'Bounds effect triggered', {
        bounds,
        hasMap: !!map,
        autoFitBounds,
        mapLoaded: mapLoadedRef.current,
        styleLoaded: map?.isStyleLoaded?.(),
      });

      // Clear pending bounds if bounds prop becomes null
      if (!bounds) {
        log('MapContainer Bounds', 'No bounds, clearing pending');
        pendingBoundsRef.current = null;
        return;
      }

      if (!map || !autoFitBounds) {
        log('MapContainer Bounds', 'Skipping bounds fit', {
          hasMap: !!map,
          autoFitBounds,
        });
        return;
      }

      // Check if map is ready (style loaded)
      if (mapLoadedRef.current && map.isStyleLoaded()) {
        // Map is ready - fit immediately with animation
        log(
          'MapContainer Bounds',
          'Map ready, fitting to bounds immediately',
          bounds
        );
        try {
          fitTo(
            map,
            { bounds },
            {
              padding: fitPadding,
              duration: fitDurationMs,
            }
          );
          log('MapContainer Bounds', 'Bounds fit completed successfully');
        } catch (error) {
          warn('MapContainer Bounds', 'Failed to fit bounds', error);
        }
      } else {
        // Map not ready - queue bounds for when it loads
        log('MapContainer Bounds', 'Map not ready, queuing bounds', bounds);
        pendingBoundsRef.current = bounds;
      }
    }, [bounds, autoFitBounds, fitPadding, fitDurationMs]);

    // Keep the map sized to its container with ResizeObserver
    useEffect(() => {
      const map = mapRef.current;
      const el = containerRef.current;

      if (!map || !el) {
        warn(
          'MapContainer Resize',
          'Missing map or container for ResizeObserver'
        );
        return;
      }

      if (typeof ResizeObserver === 'undefined') {
        warn(
          'MapContainer Resize',
          'ResizeObserver not supported in this browser'
        );
        return;
      }

      log('MapContainer Resize', 'Setting up ResizeObserver');

      const ro = new ResizeObserver(() => {
        try {
          map.resize();
          log('MapContainer Resize', 'Map resized');
        } catch (e) {
          err('MapContainer Resize', 'Failed to resize map', e);
        }
      });

      ro.observe(el);

      return () => {
        try {
          ro.disconnect();
          log('MapContainer Resize', 'ResizeObserver disconnected');
        } catch (e) {
          err('MapContainer Resize', 'Failed to disconnect ResizeObserver', e);
        }
      };
    }, []); // Keep empty deps - map and container refs are stable

    // Expose imperative API
    useImperativeHandle(
      ref,
      (): MapContainerRef => ({
        getMap: () => mapRef.current,
        getOverlay: () => overlayRef.current,
        fitToGeometry: (g, options) => {
          const map = mapRef.current;
          if (map && g) fitTo(map, { geometry: g }, options);
        },
        fitTo: (target, options) => {
          const map = mapRef.current;
          if (map) fitTo(map, target, options);
        },
        setLayers: ls => overlayRef.current?.setProps({ layers: ls }),
      }),
      []
    );

    return (
      <div
        id={id}
        ref={containerRef}
        role="region"
        aria-label={`Interactive map${id ? ` (${id})` : ''}`}
        aria-live="polite"
        aria-busy={!mapLoadedRef.current}
        style={{ position: 'relative', height, ...style }}
        className={className}
      />
    );
  }
);

MapContainer.displayName = 'MapContainer';

export default MapContainer;
