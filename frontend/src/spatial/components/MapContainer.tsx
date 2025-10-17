import type { Layer } from '@deck.gl/core';
import { GeoJsonLayer } from '@deck.gl/layers';
import { MapboxOverlay } from '@deck.gl/mapbox';
import { useColorScheme } from '@mui/material/styles';
import bbox from '@turf/bbox';
import type { Feature, FeatureCollection, Geometry } from 'geojson';
import type {
    ControlPosition,
    FitBoundsOptions,
    IControl,
    LngLatBoundsLike,
    Map as MapLibreMap,
    StyleSpecification,
} from 'maplibre-gl';
import maplibregl from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';
import React, {
    forwardRef,
    useEffect,
    useImperativeHandle,
    useMemo,
    useRef,
    useState,
} from 'react';

// ===== Types =====
export type DeckLayer = Layer;

export type FitTarget =
  | { geometry: Feature<Geometry> | FeatureCollection | Geometry }
  | { bounds: [[number, number], [number, number]] };

export type MapContainerRef = {
  /** Access the underlying MapLibre instance */
  getMap: () => MapLibreMap | null;
  /** Access the Deck.GL MapboxOverlay */
  getOverlay: () => MapboxOverlay | null;
  /** Fit the map to a given geometry */
  fitToGeometry: (
    geometry: Feature<Geometry> | FeatureCollection | Geometry,
    options?: FitBoundsOptions
  ) => void;
  /** Unified fit function for geometry or bounds */
  fitTo: (target: FitTarget, options?: FitBoundsOptions) => void;
  /** Replace all deck.gl layers */
  setLayers: (layers: DeckLayer[]) => void;
};

export type ControlSpec = {
  control: IControl;
  position?: ControlPosition;
};

export interface MapContainerProps {
  id?: string;
  /** Inline style for the map container */
  style?: React.CSSProperties;
  /** Class for the map container */
  className?: string;
  /** Initial height/width; if not using style/class, set height explicitly */
  height?: number | string;
  /** MapLibre style URL or style object */
  styleUrl?: string | StyleSpecification;
  /** Optional initial bounds to fit on first load (no animation) */
  initialBounds?: [[number, number], [number, number]];
  initialFitPadding?: number;
  /** Initial view */
  center?: [number, number];
  zoom?: number;
  bearing?: number;
  pitch?: number;

  /** Map interaction toggles (merged with MapLibre defaults) */
  interactions?: {
    scrollZoom?: boolean;
    dragRotate?: boolean;
    dragPan?: boolean;
    keyboard?: boolean;
    doubleClickZoom?: boolean;
    touchZoomRotate?: boolean | { around?: 'center' };
  };

  /** deck.gl layers to render */
  layers?: DeckLayer[];

  /** Convenience: quick GeoJSON to draw (auto-wired as a filled/stroked layer) */
  geometry?: Feature<Geometry> | FeatureCollection | null;
  /** Colors for the convenience GeoJson layer */
  geometryColors?: {
    fill?: [number, number, number, number];
    line?: [number, number, number, number];
  };

  /** Auto-fit to geometry on mount & whenever it changes */
  autoFitGeometry?: boolean;
  fitPadding?:
    | number
    | { top?: number; right?: number; bottom?: number; left?: number };
  fitDurationMs?: number;

  /** Add any MapLibre controls declaratively */
  controls?: ControlSpec[];

  /** Callbacks */
  onMap?: (map: MapLibreMap) => void;
  onError?: (e: unknown) => void;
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


// (Removed) Built-in "center on geometry" control button.

// ===== Component =====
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
      zoom = 8,
      bearing = 0,
      pitch = 0,
      interactions,
      layers = [],
      geometry = null,
      geometryColors = { fill: [66, 135, 245, 80], line: [255, 255, 255, 180] },
      autoFitGeometry = true,
      fitPadding = 24,
      fitDurationMs = 0,
      controls = [],
      onMap,
      onError,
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
    const [ready, setReady] = useState(false);

    // Memo: final deck.gl layers (bundle geometry convenience layer + user layers)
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
          })
        );
      }
      if (layers?.length) list.push(...layers);
      return list;
    }, [geometry, layers, id, geometryColors.fill, geometryColors.line]);

    // Create map ONCE
    useEffect(() => {
      if (!containerRef.current || mapRef.current) return;
      try {
        const map = new maplibregl.Map({
          container: containerRef.current,
          style: resolvedStyleUrl,
          center,
          zoom,
          bearing,
          pitch,
          // Reduce label density to prevent glyph warnings
          maxZoom: 18, // Limit max zoom to reduce label density
          // Disable animations by setting duration to 0 in fitBounds calls
          // interactions will be applied in a separate effect so they can change dynamically
        });
        mapRef.current = map;

        // Deck.gl overlay
        const overlay = new MapboxOverlay({ layers: [] });
        overlayRef.current = overlay;
        map.addControl(overlay);

        map.once('load', () => {
          // Apply initial fit to bounds before exposing ready
          if (initialBounds) {
            try {
              fitTo(map, { bounds: initialBounds }, {
                padding: initialFitPadding,
                duration: 0,
              });
            } catch (error) {
              console.warn('Failed to fit initial bounds:', error);
            }
          }

          // Small delay to ensure map is fully ready for deck.gl layers
          setTimeout(() => {
            setReady(true);
            onMap?.(map);
          }, 100);
        });
      } catch (e) {
        onError?.(e);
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
    }, []); // deliberately empty: create once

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

    // Handle style changes
    useEffect(() => {
      const map = mapRef.current;
      if (!map) return;

      // Only update style if map is loaded
      if (map.isStyleLoaded()) {
        map.setStyle(resolvedStyleUrl as StyleSpecification);
      }
    }, [resolvedStyleUrl]);

    // Handle view updates
    useEffect(() => {
      const map = mapRef.current;
      if (!map || !map.isStyleLoaded()) return;
      map.jumpTo({ center, zoom, bearing, pitch });
    }, [center, zoom, bearing, pitch]);

    // Keep deck.gl layers in sync (apply only when map is ready)
    useEffect(() => {
      const map = mapRef.current;
      if (!overlayRef.current || !ready || !map || !map.isStyleLoaded()) return;
      overlayRef.current.setProps({ layers: deckLayers });
    }, [deckLayers, ready]);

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
      if (!map || !geometry || !autoFitGeometry || !ready) return;
      fitTo(map, { geometry }, {
        padding: fitPadding as number,
        duration: fitDurationMs,
      });
    }, [geometry, autoFitGeometry, ready, fitPadding, fitDurationMs]);

    // Keep the map sized to its container with ResizeObserver
    useEffect(() => {
      const map = mapRef.current;
      const el = containerRef.current;
      if (!map || !el || typeof ResizeObserver === 'undefined') return;
      const ro = new ResizeObserver(() => map.resize());
      ro.observe(el);
      return () => ro.disconnect();
    }, []);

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
        style={{ position: 'relative', height, ...style }}
        className={className}
      />
    );
  }
);

MapContainer.displayName = 'MapContainer';

export default MapContainer;
