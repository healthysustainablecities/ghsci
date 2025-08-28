import React, {
    forwardRef,
    useEffect,
    useImperativeHandle,
    useMemo,
    useRef,
    useState,
  } from 'react';
  import maplibregl, { Map as MapLibreMap } from 'maplibre-gl';
import type { IControl, ControlPosition, LngLatBoundsLike, FitBoundsOptions, StyleSpecification } from 'maplibre-gl';
  import 'maplibre-gl/dist/maplibre-gl.css';
  import { MapboxOverlay } from '@deck.gl/mapbox';
  import type { Layer } from '@deck.gl/core';
  import { GeoJsonLayer } from '@deck.gl/layers';
  import type { Feature, FeatureCollection, Geometry } from 'geojson';
import bbox from '@turf/bbox';
  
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
    geometryColors?: { fill?: [number, number, number, number]; line?: [number, number, number, number] };
  
    /** Auto-fit to geometry on mount & whenever it changes */
    autoFitGeometry?: boolean;
    fitPadding?: number | { top?: number; right?: number; bottom?: number; left?: number };
    fitDurationMs?: number;
  
    /** Add any MapLibre controls declaratively */
    controls?: ControlSpec[];
  
    /** Callbacks */
    onMap?: (map: MapLibreMap) => void;
    onError?: (e: unknown) => void;
  }
  
  const DEFAULT_STYLE = 'https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json';
  // const DEFAULT_STYLE_LIGHT = 'https://basemaps.cartocdn.com/gl/positron-gl-style/style.json';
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
  
  // ===== Optional: a tiny built-in "center on geometry" control =====
  class CenterOnGeometryControl implements IControl {
    private _map: MapLibreMap | null = null;
    private _container!: HTMLDivElement;
    private _button!: HTMLButtonElement;
    private _getGeometry: () => Feature<Geometry> | FeatureCollection | Geometry | null;
    private _getFitOptions: () => FitBoundsOptions | undefined;
  
    constructor(
      getGeometry: () => Feature<Geometry> | FeatureCollection | Geometry | null,
      getFitOptions: () => FitBoundsOptions | undefined
    ) {
      this._getGeometry = getGeometry;
      this._getFitOptions = getFitOptions;
    }
  
    onAdd(map: MapLibreMap) {
      this._map = map;
      this._container = document.createElement('div');
      this._container.className = 'maplibregl-ctrl maplibregl-ctrl-group';
      this._button = document.createElement('button');
      this._button.type = 'button';
      this._button.title = 'Center on geometry';
      this._button.setAttribute('aria-label', 'Center on geometry');
      
      // Style the button to center the icon
      this._button.style.cssText = `
        background: transparent !important;
        border: none !important;
        display: flex !important;
        align-items: center !important;
        justify-content: center !important;
        padding: 0 !important;
        margin: 0 !important;
        width: 29px !important;
        height: 29px !important;
        cursor: pointer !important;
      `;
      
      // Use Material-UI CenterFocusStrong icon SVG path
      this._button.innerHTML =
        '<svg width="20" height="20" viewBox="0 0 24 24" aria-hidden="true" style="fill: black;"><path d="M12 8c-2.21 0-4 1.79-4 4s1.79 4 4 4 4-1.79 4-4-1.79-4-4-4zm-7 7H3v4c0 1.1.9 2 2 2h4v-2H5v-4zM5 5h4V3H5c-1.1 0-2 .9-2 2v4h2V5zm14-2h-4v2h4v4h2V5c0-1.1-.9-2-2-2zm0 16h-4v2h4c1.1 0 2-.9 2-2v-4h-2v4z"/></svg>';
      this._button.onclick = () => {
        if (!this._map) return;
        const g = this._getGeometry();
        if (!g) return;
        fitToGeometry(this._map, g, this._getFitOptions());
      };
      this._container.appendChild(this._button);
      return this._container;
    }
    onRemove() {
      this._container?.remove();
      this._map = null;
    }
  }
  
  // ===== Component =====
  export const MapContainer = forwardRef<MapContainerRef, MapContainerProps>(
    (
      {
        id,
        style,
        className,
        height = 400,
        styleUrl = DEFAULT_STYLE,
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
            style: styleUrl,
            center,
            zoom,
            bearing,
            pitch,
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
                map.fitBounds(initialBounds, { padding: initialFitPadding, duration: 0 });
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
          void (opts.scrollZoom ? map.scrollZoom.enable() : map.scrollZoom.disable());
        }
        if (typeof opts.dragRotate !== 'undefined') {
          void (opts.dragRotate ? map.dragRotate.enable() : map.dragRotate.disable());
        }
        if (typeof opts.dragPan !== 'undefined') {
          void (opts.dragPan ? map.dragPan.enable() : map.dragPan.disable());
        }
        if (typeof opts.keyboard !== 'undefined') {
          void (opts.keyboard ? map.keyboard.enable() : map.keyboard.disable());
        }
        if (typeof opts.doubleClickZoom !== 'undefined') {
          void (opts.doubleClickZoom ? map.doubleClickZoom.enable() : map.doubleClickZoom.disable());
        }
        if (typeof opts.touchZoomRotate !== 'undefined') {
          if (typeof opts.touchZoomRotate === 'object') {
            void map.touchZoomRotate.enable({ around: 'center' });
          } else {
            void (opts.touchZoomRotate ? map.touchZoomRotate.enable() : map.touchZoomRotate.disable());
          }
        }
      }, [interactions]);
  
      // Respond to view / style changes without remounting
      useEffect(() => {
        const map = mapRef.current;
        if (!map) return;
        
        // style can be swapped live - but only if map is ready
        if (styleUrl && map.isStyleLoaded() && map.getStyle()?.sprite !== styleUrl) {
          
            map.setStyle(styleUrl);
            return; // Don't update view until new style is loaded
          
        }
        
        // center / zoom / bearing / pitch - only if style is loaded
        if (map.isStyleLoaded()) {
          
            map.jumpTo({ center, zoom, bearing, pitch });
          
        }
      }, [styleUrl, center, zoom, bearing, pitch]);
  
      // Keep deck.gl layers in sync (apply only when map is ready)
      useEffect(() => {
        if (!overlayRef.current || !ready) return;
        overlayRef.current.setProps({ layers: deckLayers });
      }, [deckLayers, ready]);
  
      // Controls (recreate when array changes)
      useEffect(() => {
        const map = mapRef.current;
        if (!map) return;
  
        // Always install a CenterOnGeometryControl at the end of the list
        const controlsToAdd: ControlSpec[] = [...controls];
        controlsToAdd.push({
          control: new CenterOnGeometryControl(
            () => geometry,
            () => ({ padding: fitPadding as number, duration: fitDurationMs })
          ),
          position: 'top-right',
        });
  
        const instances: { control: IControl; position?: ControlPosition }[] = [];
        
          for (const c of controlsToAdd) {
            map.addControl(c.control, c.position);
            instances.push(c);
          }
        
        return () => {
          
            for (const c of instances) map.removeControl(c.control);
          
        };
      }, [controls, geometry, fitPadding, fitDurationMs]);
  
      // Auto-fit when geometry changes
      useEffect(() => {
        const map = mapRef.current;
        if (!map || !geometry || !autoFitGeometry || !ready) return;
                 fitToGeometry(map, geometry, { padding: fitPadding as number, duration: fitDurationMs });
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
          setLayers: (ls) => overlayRef.current?.setProps({ layers: ls }),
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
  


