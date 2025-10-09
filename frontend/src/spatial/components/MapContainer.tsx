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
function fitToGeometry(
  map: MapLibreMap,
  geometry: Feature<Geometry> | FeatureCollection | Geometry,
  options?: FitBoundsOptions
) {
  try {
    const [minX, minY, maxX, maxY] = bbox(geometry);
    const bounds: LngLatBoundsLike = [
      [minX, minY],
      [maxX, maxY],
    ];
    map.fitBounds(bounds, options);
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
      fitDurationMs = 400,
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
    const lastStyleRef = useRef<string | StyleSpecification | undefined>(
      undefined
    );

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
          // interactions will be applied in a separate effect so they can change dynamically
        });
        mapRef.current = map;
        lastStyleRef.current = resolvedStyleUrl;

        // Deck.gl overlay
        const overlay = new MapboxOverlay({ layers: [] });
        overlayRef.current = overlay;
        map.addControl(overlay);

        map.once('load', () => {
          // Reduce label density by modifying style layers
          try {
            const style = map.getStyle();
            if (style && style.layers) {
              // Reduce label density for all text layers
              style.layers.forEach((layer: any) => {
                if (layer.type === 'symbol' && layer.layout) {
                  // Increase minimum zoom for labels to reduce density
                  if (layer.layout['text-field']) {
                    layer.layout['text-min-zoom'] = 10; // Only show labels at zoom 10+
                    layer.layout['text-max-zoom'] = 16; // Hide labels at high zoom
                  }
                }
              });
              map.setStyle(style);
            }
          } catch (error) {
            console.warn('Failed to modify style for label reduction:', error);
          }

          // Apply initial fit to bounds before exposing ready
          if (initialBounds) {
            try {
              map.fitBounds(initialBounds, {
                padding: initialFitPadding,
                duration: 0,
              });
            } catch (error) {
              console.warn('Failed to fit initial bounds:', error);
            }
          }
          setReady(true);
          onMap?.(map);
        });

        // Handle style loading for live style updates
        map.on('styledata', () => {
          // Style has loaded, now safe to update view
          if (map.isStyleLoaded()) {
            map.jumpTo({ center, zoom, bearing, pitch });
          }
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

    // Respond to view / style changes without remounting
    useEffect(() => {
      const map = mapRef.current;
      if (!map) return;

      // style can be swapped live - but only if map is ready
      if (map.isStyleLoaded()) {
        const nextStyle = resolvedStyleUrl;
        const prevStyle = lastStyleRef.current;
        const changed =
          typeof nextStyle === 'string'
            ? nextStyle !== (prevStyle as string)
            : JSON.stringify(nextStyle) !== JSON.stringify(prevStyle);
        if (changed) {
          map.setStyle(nextStyle as any);
          lastStyleRef.current = nextStyle;
          return; // Don't update view until new style is loaded
        }
      }

      // center / zoom / bearing / pitch - only if style is loaded
      if (map.isStyleLoaded()) {
        map.jumpTo({ center, zoom, bearing, pitch });
      }
    }, [resolvedStyleUrl, center, zoom, bearing, pitch]);

    // Keep deck.gl layers in sync (apply only when map is ready)
    useEffect(() => {
      if (!overlayRef.current || !ready) return;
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
      fitToGeometry(map, geometry, {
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
    }, [ready]);

    // Expose imperative API
    useImperativeHandle(
      ref,
      (): MapContainerRef => ({
        getMap: () => mapRef.current,
        getOverlay: () => overlayRef.current,
        fitToGeometry: (g, options) => {
          const map = mapRef.current;
          if (map && g) fitToGeometry(map, g, options);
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
