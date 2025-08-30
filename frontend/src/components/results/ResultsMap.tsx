import { useState, useMemo, useEffect, useRef } from 'react';
import {
  Box,
  Typography,
  Paper,
  FormControl,
  InputLabel,
  Select,
  MenuItem,
  Slider,
  Grid,
  Stack,
  ListSubheader,
} from '@mui/material';
import { useListResultsApiV1ResultsGet, useListIndicatorsApiV1IndicatorsGet } from '../../generated/api';
import type { ResultItem } from '../../generated/api';
import type { ColormapName } from '../common/colormaps';
import { COLORMAPS } from '../common/colormaps';
import Legend from '../common/Legend';
import { Map as MLMap, type MapRef } from 'react-map-gl/maplibre';
import 'maplibre-gl/dist/maplibre-gl.css';

interface SelectedLayer {
  jobId: string;
  result: ResultItem;
}

interface GlobalMapConfig {
  opacity: number;
  colormap: ColormapName;
  rescale: { min: number | null; max: number | null };
}

interface ResultsMapProps {
  region?: string;
  height?: number;
  initialOpacity?: number;
  legendStyle?: {
    elevation?: number;
    border?: boolean;
    radius?: number;
  };
  sliderSteps?: {
    opacity?: number;
    rescale?: number;
  };
}

// Clean react-map-gl + MapLibre native raster source implementation for titler server
export default function ResultsMap({
  region,
  height = 600,
  initialOpacity = 0.7,
  legendStyle = { elevation: 8, border: true, radius: 0.75 },
  sliderSteps = { opacity: 0.1, rescale: 0.01 },
}: ResultsMapProps) {
  // State management
  const [selectedLayer, setSelectedLayer] = useState<SelectedLayer | null>(
    null
  );
  const [globalConfig, setGlobalConfig] = useState<GlobalMapConfig>({
    opacity: initialOpacity,
    colormap: Object.keys(COLORMAPS)[0] as ColormapName,
    rescale: { min: null, max: null }, // removed 0–1 default
  });
  const [mapLoaded, setMapLoaded] = useState(false);
  // If your tile server is TiTiler (default TMS), keep this true; set false if it serves XYZ.
  const TILE_SERVER_IS_TMS = true;
  const [rasterBounds, setRasterBounds] = useState<
    [number, number, number, number] | null
  >(null);
  const [rasterLoading, setRasterLoading] = useState(false);
  // Stats + rescale management
  const [dataStats, setDataStats] = useState<null | {
    min: number;
    max: number;
    p2?: number;
    p98?: number;
  }>(null);
  const [userRescaleDirty, setUserRescaleDirty] = useState(false);
  const [autoStretch] = useState(true);
  const [statsUnsupported, setStatsUnsupported] = useState(false); // 404 or missing endpoint
  const fetchedStatsRef = useRef<Set<string>>(new Set()); // prevent duplicate fetch (StrictMode)
  const mapRef = useRef<MapRef | null>(null);

  // Determine layer kind
  const isRaster = useMemo(() => {
    if (!selectedLayer) return false;
    const ext = (selectedLayer.result.ext || '').toLowerCase();
    return (
      selectedLayer.result.type === 'geotiff' ||
      ext === 'tif' || ext === 'tiff' || ext === 'cog'
    );
  }, [selectedLayer]);

  const isVector = useMemo(() => {
    if (!selectedLayer) return false;
    const ext = (selectedLayer.result.ext || '').toLowerCase();
    return ext === 'gpkg' || ext === 'geojson' || ext === 'parquet';
  }, [selectedLayer]);

  // Debug: Track selectedLayer changes
  useEffect(() => {
    console.log('🔄 selectedLayer State Changed:', {
      selectedLayer: selectedLayer ? {
        jobId: selectedLayer.jobId,
        resultName: selectedLayer.result.name,
        resultType: selectedLayer.result.type,
        resultExt: selectedLayer.result.ext,
        resultPath: selectedLayer.result.path
      } : null,
      isRaster,
      isVector
    });
  }, [selectedLayer, isRaster, isVector]);

  // Fetch results from API with automatic polling
  const {
    data: resultsResponse,
    isLoading,
    error,
  } = useListResultsApiV1ResultsGet({
    query: {
      refetchInterval: 5000, // Check for new results every 5 seconds
      refetchIntervalInBackground: true,
      refetchOnWindowFocus: false,
      refetchOnReconnect: false,
      staleTime: 2000,
    },
  });

  // Fetch indicators to map indicator_id -> human name
  const indicatorsQuery = useListIndicatorsApiV1IndicatorsGet();
  const indicatorNameById = useMemo(() => {
    const m = new Map<string, string>();
    const list = indicatorsQuery.data?.data || [];
    for (const ind of list) {
      if ((ind as any).id && (ind as any).name) m.set((ind as any).id as string, (ind as any).name as string);
    }
    return m;
  }, [indicatorsQuery.data?.data]);

  // Filter results by region if specified
  const filteredResults = useMemo(() => {
    const results = resultsResponse?.data || [];
    if (!region) return results;
    return results.filter(result => {
      const metadata = result.metadata as Record<string, unknown>;
      return metadata?.region === region || result.path.includes(region);
    });
  }, [resultsResponse?.data, region]);

  function getPlaceFromPath(p: string): string {
    
      const norm = p.replace(/\\/g, '/');
      const idx = norm.indexOf('/output/');
      if (idx !== -1) {
        const rest = norm.substring(idx + '/output/'.length);
        const seg = rest.split('/')[0] || 'default';
        return seg;
      }
      // fallback: try splitting on output directory name
      const parts = norm.split('/');
      const i = parts.findIndex(s => s === 'output');
      if (i !== -1 && parts[i + 1]) return parts[i + 1];
    
    return 'default';
  }

  function getIndicatorIdFromPath(p: string): string | null {
    
      const norm = p.replace(/\\/g, '/');
      const parts = norm.split('/');
      const idx = parts.findIndex(s => s === 'indicators');
      if (idx !== -1 && parts[idx + 1]) return parts[idx + 1];
    
    return null;
  }

  
  // Group by place, keeping only latest per indicator name within each place
  const groupedByPlace = useMemo(() => {
    const placeToItems = new Map<string, ResultItem[]>();
    // Use the full filteredResults so each place gets its own latest per name
    const byPlaceByName = new Map<string, Map<string, ResultItem>>();
    for (const r of filteredResults) {
      const place = getPlaceFromPath(r.path);
      const name = r.name || r.type || r.ext || 'unknown';
      let inner = byPlaceByName.get(place);
      if (!inner) {
        inner = new Map();
        byPlaceByName.set(place, inner);
      }
      const prev = inner.get(name);
      const rTime = r.modifiedAt ? Date.parse(r.modifiedAt) : 0;
      const pTime = prev?.modifiedAt ? Date.parse(prev.modifiedAt) : -1;
      if (!prev || rTime >= pTime) inner.set(name, r);
    }
    for (const [place, inner] of byPlaceByName) {
      const arr = Array.from(inner.values()).sort((a, b) => {
              const at = a.modifiedAt ? Date.parse(a.modifiedAt) : 0;
      const bt = b.modifiedAt ? Date.parse(b.modifiedAt) : 0;
        return at - bt; // oldest first within group
      });
      placeToItems.set(place, arr);
    }
    // Return sorted by place name for stable UI
    return Array.from(placeToItems.entries()).sort((a, b) => a[0].localeCompare(b[0]));
  }, [filteredResults]);

  // Flatten grouped items for lookup and default selection
  const groupedItemsFlat = useMemo(() => {
    const flat: ResultItem[] = [];
    for (const [, items] of groupedByPlace) {
      for (const it of items) flat.push(it);
    }
    return flat;
  }, [groupedByPlace]);

  // Build Select children as a single flat array (no Fragments)
  const selectOptions = useMemo(() => {
    const nodes: React.ReactNode[] = [];
    for (const [place, items] of groupedByPlace) {
      nodes.push(
        // ListSubheader can be a direct child
        <ListSubheader key={`subheader-${place}`} disableSticky>
          {place}
        </ListSubheader>
      );
      for (const result of items) {
        const indId = getIndicatorIdFromPath(result.path);
        const label = indId ? (indicatorNameById.get(indId) || indId) : result.name;
        nodes.push(
          <MenuItem key={`${result.job_id}-${result.path}`} value={result.job_id}>
            {label}
          </MenuItem>
        );
      }
    }
    return nodes;
  }, [groupedByPlace, indicatorNameById]);

  // Auto-select last (most recent) available result (only once)
  const hasAutoSelected = useRef(false);
  useEffect(() => {
    if (groupedItemsFlat.length === 0 || hasAutoSelected.current) return;
    
    console.log('📋 Available Layers:', groupedItemsFlat.map(item => ({
      jobId: item.job_id,
      name: item.name,
      type: item.type,
      ext: item.ext,
      path: item.path,
      modifiedAt: item.modifiedAt
    })));
    
    // Find the most recent result by comparing timestamps
    const mostRecent = groupedItemsFlat.reduce((latest, current) => {
      const currentTime = current.modifiedAt ? Date.parse(current.modifiedAt) : 0;
      const latestTime = latest.modifiedAt ? Date.parse(latest.modifiedAt) : 0;
      return currentTime > latestTime ? current : latest;
    });
    
    // Prefer raster layers over vector layers for auto-selection
    const rasterLayers = groupedItemsFlat.filter(item => {
      const ext = (item.ext || '').toLowerCase();
      return item.type === 'geotiff' || ext === 'tif' || ext === 'tiff' || ext === 'cog';
    });
    
    const vectorLayers = groupedItemsFlat.filter(item => {
      const ext = (item.ext || '').toLowerCase();
      return ext === 'gpkg' || ext === 'geojson' || ext === 'parquet';
    });
    
    console.log('🔍 Layer Types Found:', {
      rasterCount: rasterLayers.length,
      vectorCount: vectorLayers.length,
      rasterLayers: rasterLayers.map(l => ({ name: l.name, type: l.type, ext: l.ext })),
      vectorLayers: vectorLayers.map(l => ({ name: l.name, type: l.type, ext: l.ext }))
    });
    
    // Prefer most recent raster layer, fallback to most recent vector layer
    let preferredLayer = mostRecent;
    if (rasterLayers.length > 0) {
      preferredLayer = rasterLayers.reduce((latest, current) => {
        const currentTime = current.modifiedAt ? Date.parse(current.modifiedAt) : 0;
        const latestTime = latest.modifiedAt ? Date.parse(latest.modifiedAt) : 0;
        return currentTime > latestTime ? current : latest;
      });
      console.log('🎯 Preferring raster layer:', preferredLayer.name, preferredLayer.type);
    } else {
      console.log('🎯 No raster layers found, using vector layer:', preferredLayer.name, preferredLayer.type);
    }
    
    const currentInList = selectedLayer && groupedItemsFlat.some(r => r.job_id === selectedLayer.jobId);
    
    if (!selectedLayer || !currentInList) {
      // No layer selected or current layer not in list - select the preferred layer
      console.log('🎯 Auto-selecting preferred layer:', preferredLayer.name, preferredLayer.modifiedAt, 'Type:', preferredLayer.type);
      setSelectedLayer({ jobId: preferredLayer.job_id, result: preferredLayer });
      hasAutoSelected.current = true; // Mark as auto-selected to prevent re-running
    } else if (selectedLayer && preferredLayer.job_id !== selectedLayer.jobId) {
      // Check if there's a better layer available and auto-switch to it
      const currentTime = selectedLayer.result.modifiedAt ? Date.parse(selectedLayer.result.modifiedAt) : 0;
      const preferredTime = preferredLayer.modifiedAt ? Date.parse(preferredLayer.modifiedAt) : 0;
      
      // Only auto-switch if the preferred layer is significantly newer (more than 1 minute)
      if (preferredTime > currentTime + 60000) {
        console.log('🔄 Auto-switching to preferred layer:', preferredLayer.name, preferredLayer.modifiedAt);
        setSelectedLayer({ jobId: preferredLayer.job_id, result: preferredLayer });
      }
    }
  }, [groupedItemsFlat]); // Only run when available layers change, not on every API refresh

  // Build COG URL helper
  function buildCogUrl(rawPath: string): string {
    const STATIC_RASTERS_BASE = 'http://localhost:8000/api/v1/static/rasters/';
    if (!rawPath) return '';

    if (
      rawPath.startsWith('http://') ||
      rawPath.startsWith('https://') ||
      rawPath.startsWith('s3://')
    ) {
      return rawPath;
    }

    let localPath = rawPath;
    if (rawPath.startsWith('file://')) {
      localPath = rawPath.replace('file://', '');
    }

    localPath = localPath.replace(/^\/+/, '');
    const outputIndex = localPath.indexOf('/output/');
    if (outputIndex !== -1) {
      localPath = localPath.substring(outputIndex + '/output/'.length);
    }

    return `${STATIC_RASTERS_BASE}${localPath}`;
  }

  // Fetch raster bounds when layer is selected (raster only)
  useEffect(() => {
    if (!isRaster) return;
    if (!selectedLayer || !mapLoaded) {
      console.log('🗺️ Skipping bounds fetch:', {
        hasSelectedLayer: !!selectedLayer,
        mapLoaded,
      });
      return;
    }

    const fetchBounds = async () => {
      setRasterLoading(true);
      try {
        const cogUrl = buildCogUrl(selectedLayer.result.path);
        if (!cogUrl) {
          console.error(
            '🗺️ Cannot build COG URL for bounds fetch:',
            selectedLayer.result.path
          );
          return;
        }

        console.log('🗺️ Fetching bounds for:', cogUrl);
        const boundsUrl = `http://localhost:8000/api/v1/tiles/bounds?url=${encodeURIComponent(cogUrl)}`;
        const resp = await fetch(boundsUrl);

        if (!resp.ok) {
          throw new Error(`HTTP ${resp.status}: ${resp.statusText}`);
        }

        const boundsData = await resp.json();
        console.log('🗺️ Received bounds data:', boundsData);

        if (
          boundsData.west !== undefined &&
          boundsData.south !== undefined &&
          boundsData.east !== undefined &&
          boundsData.north !== undefined
        ) {
          console.log('🗺️ Setting raster bounds:', [
            boundsData.west,
            boundsData.south,
            boundsData.east,
            boundsData.north,
          ]);
          setRasterBounds([
            boundsData.west,
            boundsData.south,
            boundsData.east,
            boundsData.north,
          ]);

          // Fit map to raster bounds
          if (mapRef.current) {
            console.log('🗺️ Fitting map to bounds');
            mapRef.current.getMap().fitBounds(
              [
                [boundsData.west, boundsData.south], // [lng, lat] - southwest corner
                [boundsData.east, boundsData.north], // [lng, lat] - northeast corner
              ],
              { padding: 50, duration: 0 }
            );
          }
        } else {
          console.error(
            '🗺️ Invalid bounds structure in response data:',
            boundsData
          );
        }
      } catch (error) {
        console.error('🗺️ Failed to fetch raster bounds:', error);
      } finally {
        setRasterLoading(false);
      }
    };

    fetchBounds();
  }, [selectedLayer, mapLoaded, isRaster]); // (bounds fetch effect raster only)

  // Add/remove raster layer when selected layer changes (raster only)
  useEffect(() => {
    if (!isRaster) return;
    if (!mapLoaded || !mapRef.current || !selectedLayer || !rasterBounds) {
      console.log('🗺️ Skipping raster layer creation:', {
        mapLoaded,
        hasMapRef: !!mapRef.current,
        hasSelectedLayer: !!selectedLayer,
        hasRasterBounds: !!rasterBounds,
      });
      return;
    }

    const map = mapRef.current.getMap();
    // Attach a one-time error listener (idempotent-ish)
    if (!(map as any)._ghsciErrorHooked) {
      (map as any)._ghsciErrorHooked = true;
      map.on('error', e => {
        console.error(
          '🧩 Map error event (could include tile/source issues):',
          e && e.error
        );
      });
    }

    const cogUrl = buildCogUrl(selectedLayer.result.path);
    if (!cogUrl) {
      console.error('🗺️ Cannot build COG URL for:', selectedLayer.result.path);
      return;
    }

    console.log('🗺️ Adding raster layer:', {
      selectedLayer: selectedLayer.result.name,
      cogUrl,
      rasterBounds,
      colormap: globalConfig.colormap,
      rescale: globalConfig.rescale,
    });

    // Remove existing raster layer if any
    if (map.getLayer('raster-layer')) {
      console.log('🗺️ Removing existing raster layer');
      map.removeLayer('raster-layer');
    }
    if (map.getSource('raster-source')) {
      console.log('🗺️ Removing existing raster source');
      map.removeSource('raster-source');
    }

    // Build tile URL
    let tileUrl = `http://localhost:8000/api/v1/tiles/{z}/{x}/{y}.webp?url=${encodeURIComponent(cogUrl)}&colormap=${globalConfig.colormap}`;

    // Only append rescale if BOTH bounds are non-null AND not the default placeholder (avoid accidental clipping)
    if (globalConfig.rescale.min != null && globalConfig.rescale.max != null) {
      tileUrl += `&rescale=${globalConfig.rescale.min},${globalConfig.rescale.max}`;
    }

    const finalTileUrl = tileUrl;

    // Ensure bounds are valid before adding source
    if (rasterBounds && rasterBounds.length === 4) {
      console.log('🗺️ Adding raster source with bounds:', rasterBounds);
      try {
        // 1. Add the source first
        // MapLibre expects bounds as [west, south, east, north]
        // Our rasterBounds array is [west, south, east, north]
        map.addSource('raster-source', {
          type: 'raster',
          tiles: [finalTileUrl],
          tileSize: 256,
          bounds: [
            rasterBounds[0],
            rasterBounds[1],
            rasterBounds[2],
            rasterBounds[3],
          ],
          scheme: TILE_SERVER_IS_TMS ? 'tms' : 'xyz', // ⚠️ Critical: align Y indexing with server
          // minzoom / maxzoom optional:
          minzoom: 0,
          maxzoom: 22,
        });

        console.log('🗺️ Raster source added successfully');

        // 2. Add the layer immediately after source
        map.addLayer({
          id: 'raster-layer',
          type: 'raster',
          source: 'raster-source',
          paint: { 'raster-opacity': globalConfig.opacity },
        });

        // Optional: ensure it is above OSM (should already be, but explicit is safer)
        if (map.getLayer('osm-layer')) {
          map.moveLayer('raster-layer');
        }

        // Disable any previous tile boundary debugging (ensure no grid lines)
        (map as any).showTileBoundaries = false;

        // QUICK TILE PROBE (choose a zoom that likely intersects the small raster footprint)
        const probeZoom = 12; // adjust if your raster is very small/large
        const centerLon = (rasterBounds[0] + rasterBounds[2]) / 2;
        const centerLat = (rasterBounds[1] + rasterBounds[3]) / 2;
        const { x: xyzX, y: xyzY } = lngLatToXYZTile(
          centerLon,
          centerLat,
          probeZoom
        );
        const tmsY = 2 ** probeZoom - 1 - xyzY;
        const chosenY = TILE_SERVER_IS_TMS ? tmsY : xyzY;

        const probeTileUrl = finalTileUrl
          .replace('{z}', String(probeZoom))
          .replace('{x}', String(xyzX))
          .replace('{y}', String(chosenY));

        console.log('🧪 Probing representative tile:', {
          probeZoom,
          xyzX,
          xyzY,
          tmsY,
          usedY: chosenY,
          url: probeTileUrl,
        });

        fetch(probeTileUrl)
          .then(r => {
            console.log(
              `🧪 Probe tile status (${probeZoom}/${xyzX}/${chosenY}${TILE_SERVER_IS_TMS ? ' TMS' : ' XYZ'}):`,
              r.status,
              r.statusText
            );
            if (!r.ok) throw new Error(`Probe tile HTTP ${r.status}`);
            return r.blob();
          })
          .then(b => {
            console.log(`🧪 Probe tile size(bytes): ${b.size}`);
            if (b.size < 150) {
              console.warn(
                '⚠️ Probe tile very small; if map still blank verify scheme (TMS vs XYZ) and data value range/rescale.'
              );
            }
          })
          .catch(err => {
            console.error(
              '❌ Probe tile fetch failed (check scheme or server logs):',
              err
            );
          });
      } catch (error) {
        console.error('🗺️ Error adding source or layer:', error);
      }
    } else {
      console.error('🗺️ Invalid raster bounds:', rasterBounds);
    }

    // Cleanup function to remove source and layer when component unmounts or dependencies change
    return () => {
      try {
        if (map.getLayer('raster-layer')) {
          map.removeLayer('raster-layer');
        }
        if (map.getSource('raster-source')) {
          map.removeSource('raster-source');
        }
      } catch (error) {
        console.error('🗺️ Error during cleanup:', error);
      }
    };
  }, [
    selectedLayer?.jobId,
    selectedLayer?.result.path, // 🔑 ensure layer refreshes when path changes
    mapLoaded,
    rasterBounds,
    globalConfig.colormap,
    globalConfig.rescale,
    isRaster,
  ]);

  // Update raster opacity when it changes
  useEffect(() => {
    if (!mapLoaded || !mapRef.current) return;

    const map = mapRef.current.getMap();
    if (map.getLayer('raster-layer')) {
      map.setPaintProperty(
        'raster-layer',
        'raster-opacity',
        globalConfig.opacity
      );
    }
  }, [globalConfig.opacity, mapLoaded]);

  // Add vector layer when selected (vector only)
  useEffect(() => {
    if (!isVector || !mapLoaded || !mapRef.current || !selectedLayer) return;

    const map = mapRef.current.getMap();

    // Clean up any raster remnants
    if (map.getLayer('raster-layer')) map.removeLayer('raster-layer');
    if (map.getSource('raster-source')) map.removeSource('raster-source');

    // Remove previous vector
    if (map.getLayer('vector-layer')) map.removeLayer('vector-layer');
    if (map.getSource('vector-source')) map.removeSource('vector-source');

    try {
      // 1) Fit to server-computed bounds to avoid heavy client parsing
      const boundsUrl = `http://localhost:8000/api/v1/vectors/bounds?` +
        new URLSearchParams({
          path: selectedLayer.result.path,
          target_crs: 'EPSG:4326',
        }).toString();

      fetch(boundsUrl)
        .then(r => r.json())
        .then(b => {
          if (b && b.west != null && b.south != null && b.east != null && b.north != null) {
            map.fitBounds([[b.west, b.south], [b.east, b.north]], { padding: 50, duration: 0 });
          }
        })
        .catch(err => console.error('🗺️ Vector bounds fetch error:', err));

      // 2) Load GeoJSON without bbox
      const vectorUrl = `http://localhost:8000/api/v1/vectors/geojson?` +
        new URLSearchParams({
          path: selectedLayer.result.path,
          target_crs: 'EPSG:4326',
          limit: '50000',
        }).toString();

      map.addSource('vector-source', { type: 'geojson', data: vectorUrl });

      // Color by length (meters) with a simple two-stop Viridis-like ramp; width by zoom
      map.addLayer({
        id: 'vector-layer',
        type: 'line',
        source: 'vector-source',
        layout: { 'line-cap': 'round', 'line-join': 'round' },
        paint: {
          'line-color': [
            'interpolate', ['linear'], ['coalesce', ['to-number', ['get', 'length']], 0],
            0,    '#ffffb2',
            400,  '#fecc5c',
            800,  '#fd8d3c',
            1200, '#f03b20',
            1600, '#bd0026'
          ],
          // Thickness by zoom level
          'line-width': [
            'interpolate', ['linear'], ['zoom'],
            10, 1.5,
            14, 2.5,
            16, 4.0,
            18, 6.0
          ]
        },
      });
    } catch (e) {
      console.error('🗺️ Failed adding vector layer:', e);
    }

    return () => {
      try {
        if (map.getLayer('vector-layer')) map.removeLayer('vector-layer');
        if (map.getSource('vector-source')) map.removeSource('vector-source');
      } catch (e) {
        console.error('🗺️ Vector cleanup error:', e);
      }
    };
  }, [isVector, mapLoaded, selectedLayer?.jobId, selectedLayer?.result.path]);

  // Remove the duplicate colormap/rescale update effect since it's now handled by the main effect
  // The main effect will recreate the layer when colormap or rescale changes

  // Add small helper to compute tile indices (XYZ) for a lon/lat/zoom
  function lngLatToXYZTile(lon: number, lat: number, z: number) {
    const n = 2 ** z;
    const x = Math.floor(((lon + 180) / 360) * n);
    const latRad = (lat * Math.PI) / 180;
    const y = Math.floor(
      ((1 - Math.log(Math.tan(latRad) + 1 / Math.cos(latRad)) / Math.PI) / 2) *
        n
    );
    return { x, y };
  }

  // Fetch raster statistics (auto-rescale) — raster only
  useEffect(() => {
    if (!selectedLayer || !isRaster) return;
    const cogUrl = buildCogUrl(selectedLayer.result.path);
    if (!cogUrl) return;
    if (statsUnsupported) return;
    const statsKey = cogUrl + '|' + autoStretch + '|' + selectedLayer.jobId;
    if (fetchedStatsRef.current.has(statsKey)) return; // already fetched this combo
    fetchedStatsRef.current.add(statsKey);
    let aborted = false;
    (async () => {
      try {
        console.log('📊 Fetching stats for:', cogUrl);
        const url = `http://localhost:8000/api/v1/tiles/statistics?url=${encodeURIComponent(cogUrl)}`;
        const resp = await fetch(url);
        if (!resp.ok) {
          if (resp.status === 404) {
            console.warn(
              '📊 Stats endpoint returned 404. Disabling statistics for this layer.'
            );
            if (!aborted) setStatsUnsupported(true);
          } else {
            console.warn('📊 Stats HTTP', resp.status);
          }
          return;
        }
        const json = await resp.json();
        let bandStats: any;
        if (json.bands) {
          bandStats = json.bands[Object.keys(json.bands)[0]];
        } else if (json.statistics) {
          bandStats = json.statistics[Object.keys(json.statistics)[0]];
        } else {
          bandStats = json;
        }
        if (!bandStats) return;
        const realMin = Number(bandStats.min);
        const realMax = Number(bandStats.max);
        const p2 = bandStats.percentile_2 ?? bandStats.p2;
        const p98 = bandStats.percentile_98 ?? bandStats.p98;
        if (aborted) return;
        setDataStats({ min: realMin, max: realMax, p2, p98 });
        if (!userRescaleDirty) {
          const useMin = autoStretch && p2 != null ? p2 : realMin;
          const useMax = autoStretch && p98 != null ? p98 : realMax;
          setGlobalConfig(prev => ({
            ...prev,
            rescale: { min: useMin, max: useMax },
          }));
          console.log('📊 Applied auto rescale:', { useMin, useMax });
        }
      } catch (e) {
        console.error('📊 Stats fetch error:', e);
      }
    })();
    return () => {
      aborted = true;
    };
  }, [selectedLayer, autoStretch, userRescaleDirty, statsUnsupported, isRaster]);

  // Reset rescale dirty when layer changes
  useEffect(() => {
    setUserRescaleDirty(false);
    setDataStats(null);
    setStatsUnsupported(false);
  }, [selectedLayer?.jobId, selectedLayer?.result.path]);

  // (place after other hooks, before return) derive legend range without 0–1 fallback
  const legendMin = globalConfig.rescale.min ?? dataStats?.min ?? null;
  const legendMax = globalConfig.rescale.max ?? dataStats?.max ?? null;

  // Use same basemap style as MapContainer
  const BASE_STYLE_URL = 'https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json';

  // Main component render
  return (
    <Box
      sx={{ display: 'flex', flexDirection: 'column', height, minHeight: 0 }}
    >
      {/* Loading state */}
      {isLoading && (
        <Paper sx={{ p: 3, textAlign: 'center', height }}>
          <Typography>Loading results...</Typography>
        </Paper>
      )}

      {/* Error state */}
      {error && (
        <Paper sx={{ p: 3, textAlign: 'center', height }}>
          <Typography color="error">
            Error loading results: {error.message}
          </Typography>
        </Paper>
      )}

      {/* No results state */}
      {!isLoading && !error && filteredResults.length === 0 && (
        <Paper sx={{ p: 3, textAlign: 'center', height }}>
          <Typography color="text.secondary">
            {region
              ? `No results available for region: ${region}`
              : 'No results available'}
          </Typography>
        </Paper>
      )}

      {/* Main content when we have results */}
      {!isLoading && !error && filteredResults.length > 0 && (
        <>
          {/* Controls Section */}
          <Box sx={{ p: 2 }}>
            <Grid container spacing={2}>
              <Grid size={4}>
                <FormControl size="small" fullWidth>
                  <InputLabel id="layer-select-label">
                    Choose a layer to display
                  </InputLabel>
                  <Select
                    labelId="layer-select-label"
                    id="layer-select"
                    value={
                      groupedItemsFlat.length === 0
                        ? ''
                        : String(
                            selectedLayer && groupedItemsFlat.some(r => r.job_id === selectedLayer.jobId)
                              ? selectedLayer.jobId
                              : (groupedItemsFlat[0]?.job_id ?? '')
                          )
                    }
                    label="Choose a layer to display"
                    onChange={e => {
                      const jobId = String(e.target.value);
                      console.log('🎯 Layer Selection Change:', { jobId });
                      
                      const result = groupedItemsFlat.find(r => r.job_id === jobId);
                      console.log('🎯 Found Result:', result);
                      
                      if (result) {
                        console.log('🎯 Setting Selected Layer:', {
                          jobId,
                          resultName: result.name,
                          resultType: result.type,
                          resultExt: result.ext,
                          resultPath: result.path
                        });
                        setSelectedLayer({ jobId, result });
                      } else {
                        console.error('🎯 No result found for jobId:', jobId);
                      }
                    }}
                  >
                    {selectOptions}
                  </Select>
                </FormControl>
              </Grid>

              <Grid size={4}>
                <FormControl size="small" fullWidth disabled={!isRaster}>
                  <InputLabel id="colormap-select-label">Colormap</InputLabel>
                  <Select
                    labelId="colormap-select-label"
                    id="colormap-select"
                    value={globalConfig.colormap}
                    label="Colormap"
                    onChange={e => {
                      setGlobalConfig(prev => ({
                        ...prev,
                        colormap: e.target.value as ColormapName,
                      }));
                    }}
                  >
                    {Object.entries(COLORMAPS).map(([key, colormap]) => (
                      <MenuItem key={key} value={key}>
                        {colormap.name}
                      </MenuItem>
                    ))}
                  </Select>
                </FormControl>
              </Grid>

              <Grid size={4}>
                <Stack direction="row" spacing={1} alignItems="center">
                  <Typography variant="body2" color="text.secondary">
                    Opacity
                  </Typography>
                  <Slider
                    disabled={!isRaster}
                    value={globalConfig.opacity}
                    onChange={(_, newValue) => {
                      setGlobalConfig(prev => ({
                        ...prev,
                        opacity: newValue as number,
                      }));
                    }}
                    step={sliderSteps.opacity}
                    min={0}
                    max={1}
                    valueLabelDisplay="auto"
                    size="small"
                  />
                </Stack>
              </Grid>
            </Grid>
          </Box>

          {/* Map Section */}
          <Box
            sx={{
              flex: 1,
              position: 'relative, minHeight: 0'.replace(',', ''),
            }}
          >
            <MLMap
              ref={mapRef}
              // (Optional) Add an explicit initialViewState to avoid a blank globe before fitBounds runs
              initialViewState={{ longitude: 0, latitude: 0, zoom: 2 }}
              mapStyle={BASE_STYLE_URL}
              style={{ width: '100%', height: '100%' }}
              onLoad={() => {
                console.log('🗺️ MapLibre map loaded successfully!');
                // (Optional safety) Ensure container resize triggers layout
                mapRef.current?.getMap().resize();
                setMapLoaded(true);
              }}
              onError={e => {
                console.error('❌ MapLibre root-level error:', e);
              }}
            />
          </Box>

          {/* Legend */}
          {selectedLayer &&
            globalConfig.colormap &&
            legendMin != null &&
            legendMax != null && (
              <Box
                sx={{
                  position: 'absolute',
                  top: 10,
                  left: '50%',
                  transform: 'translateX(-50%)',
                  zIndex: 1000,
                }}
              >
                <Legend
                  mode="continuous"
                  continuous={{
                    colormap: globalConfig.colormap,
                    min: legendMin,
                    max: legendMax,
                    title: selectedLayer.result.name,
                  }}
                  elevation={legendStyle.elevation}
                  border={legendStyle.border}
                  radius={legendStyle.radius}
                />
              </Box>
            )}

          {/* Raster Loading Indicator */}
          {rasterLoading && (
            <Box
              sx={{
                position: 'absolute',
                top: 10,
                right: 10,
                zIndex: 1000,
                bgcolor: 'rgba(255, 255, 255, 0.9)',
                borderRadius: 1,
                px: 2,
                py: 1,
                boxShadow: 2,
              }}
            >
              <Typography variant="body2" color="text.secondary">
                Loading raster...
              </Typography>
            </Box>
          )}
        </>
      )}
    </Box>
  );
}
