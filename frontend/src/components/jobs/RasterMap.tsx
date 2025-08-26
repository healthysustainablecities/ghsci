import { useState, useEffect, useMemo, useRef } from 'react';
import { Box, Typography, FormControl, InputLabel, Select, MenuItem, Slider, Stack } from '@mui/material';
import { MapContainer, type MapContainerRef } from '../../spatial/components/MapContainer';
import { TileLayer } from '@deck.gl/geo-layers';
import { BitmapLayer } from '@deck.gl/layers';
import type { JobResponse } from '../../generated/api';
import Legend from '../common/Legend';
import type { ColormapName } from '../common/colormaps';

interface RasterMapProps {
  job: JobResponse;
  height: number;
  // Legend configuration
  legend?: {
    mode: 'continuous' | 'categorical';
    continuous?: {
      colormap?: ColormapName;
      min?: number;
      max?: number;
      orientation?: 'horizontal' | 'vertical';
      dense?: boolean;
      units?: string;
      title?: string;
    };
    categorical?: {
      title?: string;
      items: Array<{ label: string; color: string }>;
      dense?: boolean;
      orientation?: 'horizontal' | 'vertical';
      columns?: number;
      swatchSize?: number;
      swatchShape?: 'square' | 'circle';
    };
    // Overlay styling
    elevation?: number;
    border?: boolean;
    radius?: number;
  };
}

export default function RasterMap({ job, height, legend }: RasterMapProps) {
  const mapRef = useRef<MapContainerRef>(null);
  const [cogUrl, setCogUrl] = useState<string | null>(null);
  const [rasterBounds, setRasterBounds] = useState<[number, number, number, number] | null>(null);
  const [isLoadingRaster, setIsLoadingRaster] = useState(false);
  const [rasterError, setRasterError] = useState<string | null>(null);
  const [colormap, setColormap] = useState<string>('cividis');
  const [opacity, setOpacity] = useState<number>(0.5);
  const [rescale, setRescale] = useState<{ min: number | null; max: number | null }>({ min: null, max: null });
  const [extent, setExtent] = useState<[number, number, number, number] | null>(null);
  const hasFittedRef = useRef(false);
  const [initialBounds, setInitialBounds] = useState<[[number, number],[number, number]] | null>(null);

  const effectiveLegend = useMemo(() => {
    if (legend) return legend;
    return {
      mode: 'continuous' as const,
      continuous: {
        colormap: (colormap as ColormapName),
        min: rescale.min ?? 0,
        max: rescale.max ?? 1,
        orientation: 'horizontal' as const,
        dense: true,
      },
      border: true,
      elevation: 0,
      radius: 0.75,
    };
  }, [legend, colormap, rescale.min, rescale.max]);

  // Find the first raster output
  const rasterOutput = useMemo(() => {
    if (!job.outputs) return null;
    
    // Look for common raster file extensions
    for (const [key, value] of Object.entries(job.outputs)) {
      if (typeof value === 'string' && /\.(tif|tiff|png|jpg|jpeg)$/i.test(value)) {
        return { key, path: value };
      }
    }
    return null;
  }, [job.outputs]);
  // Resolve COG URL and fetch bounds
  useEffect(() => {
    if (!rasterOutput) return;
    setIsLoadingRaster(true);
    setRasterError(null);

    const run = async () => {
      try {
        // Convert absolute job output path to static HTTP URL served by backend
        const basePath = '/Users/rschifan/Desktop/projects/ghsci/output/';
        const relativePath = rasterOutput.path.replace(basePath, '');
        const httpUrl = `http://localhost:8000/api/v1/static/rasters/${relativePath}`;
        setCogUrl(httpUrl);

        // Fetch bounds for auto-fit
        const boundsUrl = `http://localhost:8000/api/v1/tiles/bounds?url=${encodeURIComponent(httpUrl)}`;
        const resp = await fetch(boundsUrl);
        if (!resp.ok) throw new Error(`HTTP ${resp.status}: ${resp.statusText}`);
        const b = await resp.json();
        const bounds: [number, number, number, number] = [b.west, b.south, b.east, b.north];
        setRasterBounds(bounds);
        setExtent(bounds);
        setInitialBounds([[bounds[0], bounds[1]],[bounds[2], bounds[3]]]);

        // Fetch info for percentile defaults
        const infoUrl = `http://localhost:8000/api/v1/tiles/info?url=${encodeURIComponent(httpUrl)}`;
        try {
          const infoResp = await fetch(infoUrl);
          if (infoResp.ok) {
            const info = await infoResp.json();
            const stats = info?.statistics;
            if (stats?.p2 != null && stats?.p98 != null) {
              setRescale({ min: Number(stats.p2), max: Number(stats.p98) });
            } else if (stats?.min != null && stats?.max != null) {
              setRescale({ min: Number(stats.min), max: Number(stats.max) });
            } else {
              setRescale({ min: 0, max: 1 });
            }
          } else {
            setRescale({ min: 0, max: 1 });
          }
        } catch {
          setRescale({ min: 0, max: 1 });
        }
        setIsLoadingRaster(false);
      } catch (error) {
        console.error('Error preparing raster tiles:', error);
        setRasterError(`Failed to prepare raster tiles: ${error}`);
        setIsLoadingRaster(false);
      }
    };

    run();
  }, [rasterOutput]);

  // Reset fit when raster changes
  useEffect(() => {
    hasFittedRef.current = false;
  }, [cogUrl]);

  // Create TileLayer for server-side colorized tiles
  type BoundsBBox = { west: number; south: number; east: number; north: number };

  const tileLayer = useMemo(() => {
    if (!cogUrl) return null;
    const rescaleParam = rescale.min != null && rescale.max != null ? `&rescale=${rescale.min},${rescale.max}` : '';
    const template = `http://localhost:8000/api/v1/tiles/{z}/{x}/{y}.webp?url=${encodeURIComponent(cogUrl)}&colormap=${encodeURIComponent(colormap)}${rescaleParam}&maskZeros=false`;
    return new TileLayer({
      id: 'raster-tiles',
      data: template,
      minZoom: 0,
      maxZoom: 22,
      tileSize: 512,
      refinementStrategy: 'no-overlap',
      extent: extent ?? undefined,
      updateTriggers: { renderSubLayers: [opacity, colormap, rescale.min, rescale.max] },
      renderSubLayers: (props) => {
        if (!props.data) return null;
        const tileLike = (props as unknown as { tile?: { bbox?: BoundsBBox; bounds?: BoundsBBox } }).tile;
        const candidate = tileLike?.bbox ?? tileLike?.bounds;
        const bbox: BoundsBBox = candidate && typeof candidate === 'object' &&
          'west' in candidate && 'south' in candidate && 'east' in candidate && 'north' in candidate
          ? (candidate as BoundsBBox)
          : { west: 0, south: 0, east: 0, north: 0 };
        const { west, south, east, north } = bbox;
        const tid = `${props.id}-bitmap-op-${Math.round(opacity * 100)}`;
        return new BitmapLayer({
          id: tid,
          image: props.data,
          bounds: [west, south, east, north],
          opacity,
          parameters: {
            textureMinFilter: 'linear',
            textureMagFilter: 'linear'
          }
        });
      }
    });
  }, [cogUrl, colormap, opacity, rescale.min, rescale.max, extent]);

  // Fit bounds deterministically (no animation) with retries until map/style is ready
  useEffect(() => {
    if (!rasterBounds || !mapRef.current || !tileLayer || hasFittedRef.current) return;
    const map = mapRef.current.getMap?.();
    if (!map) return;

    let attempts = 0;
    const maxAttempts = 12; // ~1.2s total
    const padding = 32;

    const tryFit = () => {
      if (hasFittedRef.current) return;
      const container = map.getContainer?.();
      const w = container?.clientWidth ?? 0;
      const h = container?.clientHeight ?? 0;
      const ready = typeof map.isStyleLoaded === 'function' ? map.isStyleLoaded() : true;
      if (w > 0 && h > 0 && ready) {
        try {
          map.fitBounds(
            [
              [rasterBounds[0], rasterBounds[1]],
              [rasterBounds[2], rasterBounds[3]]
            ],
            { padding, duration: 500 }
          );
          hasFittedRef.current = true;
          return;
        } catch {
          // ignore
        }
      }
      if (attempts++ < maxAttempts) setTimeout(tryFit, 100);
    };

    tryFit();
  }, [rasterBounds, tileLayer]);

  if (isLoadingRaster) {
    return (
      <Box sx={{ height, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        <Typography>Loading raster tiles...</Typography>
      </Box>
    );
  }

  if (rasterError) {
    return (
      <Box sx={{ height, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        <Typography color="error">{rasterError}</Typography>
      </Box>
      );
  }

  if (!tileLayer) {
    return (
      <Box sx={{ height, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        <Typography>No vector data available</Typography>
      </Box>
    );
  }

  return (
    <Box sx={{ height, width: '100%', display: 'flex', flexDirection: 'column' }}>
      
      <Box sx={{ p: 0, px: 1, py: 0.5, bgcolor: (theme) => theme.palette.background.paper}}>
        <Stack direction="row" spacing={2} alignItems="center" flexWrap="wrap">
          <FormControl size="small" sx={{ minWidth: 150 }}>
            <InputLabel id="colormap-label">Colormap</InputLabel>
            <Select
              labelId="colormap-label"
              label="Colormap"
              value={colormap}
              onChange={(e) => setColormap(e.target.value)}
            >
              <MenuItem value="viridis">viridis</MenuItem>
              <MenuItem value="magma">magma</MenuItem>
              <MenuItem value="plasma">plasma</MenuItem>
              <MenuItem value="inferno">inferno</MenuItem>
              <MenuItem value="cividis">cividis</MenuItem>
              <MenuItem value="Greys">Greys</MenuItem>
            </Select>
          </FormControl>
          
          <Box sx={{ width: 220 }}>
            <Typography variant="caption" fontSize={11}>Opacity</Typography>
            <Slider
              size="small"
              value={opacity}
              onChange={(_, v) => setOpacity(v as number)}
              min={0.1}
              max={1}
              step={0.05}
            />
          </Box>

          <Box sx={{ flex: 1, minWidth: 220 }}>
            <Typography variant="caption" fontSize={11}>Legend</Typography>
            <Legend
              mode={effectiveLegend.mode}
              continuous={effectiveLegend.mode === 'continuous' ? {
                colormap: effectiveLegend.continuous?.colormap ?? (colormap as ColormapName),
                min: effectiveLegend.continuous?.min ?? (rescale.min ?? 0),
                max: effectiveLegend.continuous?.max ?? (rescale.max ?? 1),
                orientation: effectiveLegend.continuous?.orientation ?? 'horizontal',
                dense: effectiveLegend.continuous?.dense ?? true,
                units: effectiveLegend.continuous?.units,
                title: effectiveLegend.continuous?.title
              } : undefined}
              categorical={effectiveLegend.mode === 'categorical' ? effectiveLegend.categorical : undefined}
              elevation={effectiveLegend.elevation}
              border={effectiveLegend.border}
              radius={effectiveLegend.radius}
            />
          </Box>
        </Stack>
      </Box>
      <Box sx={{ flex: 1, minHeight: 0 }}>
        {initialBounds && (
          <MapContainer
            ref={mapRef}
            height="100%"
            style={{ width: '100%', height: '100%' }}
            layers={[tileLayer]}
            autoFitGeometry={false}
            fitPadding={0}
            initialBounds={initialBounds}
            initialFitPadding={32}

            interactions = {{'scrollZoom':false}}
          />
        )}
      </Box>
    </Box>
  );
}
