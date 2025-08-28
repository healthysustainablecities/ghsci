import { useState, useEffect, useMemo, useRef } from 'react';
import { Box, Typography, FormControl, InputLabel, Select, MenuItem, Slider, Stack } from '@mui/material';
import { MapContainer, type MapContainerRef } from '../../spatial/components/MapContainer';
import Legend from '../common/Legend';
import type { ColormapName } from '../common/colormaps';

interface RasterMapProps {
  rasterUrl: string;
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

export default function RasterMap({ rasterUrl, height, legend }: RasterMapProps) {
  const mapRef = useRef<MapContainerRef>(null);
  const [rasterBounds, setRasterBounds] = useState<[number, number, number, number] | null>(null);
  const [rasterError, setRasterError] = useState<string | null>(null);
  const [colormap, setColormap] = useState<string>('cividis');
  const [opacity, setOpacity] = useState<number>(0.5);
  const [rescale, setRescale] = useState<{ min: number | null; max: number | null }>({ min: null, max: 1 });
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

  // Resolve COG URL and fetch bounds
  useEffect(() => {
    if (!rasterUrl) return;
    setRasterError(null);

    const run = async () => {
      try {
        // Fetch bounds for auto-fit
        const boundsUrl = `http://localhost:8000/api/v1/tiles/bounds?url=${encodeURIComponent(rasterUrl)}`;
        const resp = await fetch(boundsUrl);
        if (!resp.ok) throw new Error(`HTTP ${resp.status}: ${resp.statusText}`);
        
        const boundsData = await resp.json();
        if (boundsData.bounds) {
          setRasterBounds(boundsData.bounds);
          setInitialBounds([
            [boundsData.bounds[1], boundsData.bounds[0]],
            [boundsData.bounds[3], boundsData.bounds[2]]
          ]);
        }
      } catch (error) {
        console.error('Failed to fetch raster bounds:', error);
        setRasterError(error instanceof Error ? error.message : 'Unknown error');
      }
    };

    run();
  }, [rasterUrl]);

  // Auto-fit map to raster bounds
  useEffect(() => {
    if (!mapRef.current || !initialBounds || hasFittedRef.current) return;
    
    try {
      mapRef.current.fitToGeometry({
        type: 'Feature',
        geometry: {
          type: 'Polygon',
          coordinates: [[
            [initialBounds[0][1], initialBounds[0][0]],
            [initialBounds[1][1], initialBounds[0][0]],
            [initialBounds[1][1], initialBounds[1][0]],
            [initialBounds[0][1], initialBounds[1][0]],
            [initialBounds[0][1], initialBounds[0][0]]
          ]]
        },
        properties: {}
      });
      hasFittedRef.current = true;
    } catch (error) {
      console.error('Failed to fit map to raster bounds:', error);
    }
  }, [initialBounds]);

  // Create tile-based raster layer using the titler server
  const layers = useMemo(() => {
    if (!rasterUrl || rasterError) return [];
    
    // Instead of BitmapLayer, we'll use the MapContainer's built-in tile support
    // The MapContainer will handle the tile loading from your titler server
    return [];
  }, [rasterUrl, rasterError]);

  if (rasterError) {
    return (
      <Box sx={{ height, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        <Typography color="error">Failed to load raster: {rasterError}</Typography>
      </Box>
    );
  }

  return (
    <Box sx={{ height }}>
      {/* Controls */}
      <Stack direction="row" spacing={2} sx={{ mb: 2, p: 2, bgcolor: 'background.paper', borderRadius: 1 }}>
        <FormControl size="small" sx={{ minWidth: 120 }}>
          <InputLabel>Colormap</InputLabel>
          <Select
            value={colormap}
            label="Colormap"
            onChange={(e) => setColormap(e.target.value)}
          >
            <MenuItem value="cividis">Cividis</MenuItem>
            <MenuItem value="viridis">Viridis</MenuItem>
            <MenuItem value="plasma">Plasma</MenuItem>
            <MenuItem value="inferno">Inferno</MenuItem>
            <MenuItem value="magma">Magma</MenuItem>
            <MenuItem value="turbo">Turbo</MenuItem>
          </Select>
        </FormControl>
        
        <Box sx={{ minWidth: 120 }}>
          <Typography variant="caption" gutterBottom>
            Opacity: {Math.round(opacity * 100)}%
          </Typography>
          <Slider
            value={opacity}
            onChange={(_, value) => setOpacity(value as number)}
            min={0}
            max={1}
            step={0.1}
            size="small"
          />
        </Box>
        
        <Box sx={{ minWidth: 120 }}>
          <Typography variant="caption" gutterBottom>
            Min: {rescale.min ?? 'auto'}
          </Typography>
          <Slider
            value={rescale.min ?? 0}
            onChange={(_, value) => setRescale(prev => ({ ...prev, min: value as number }))}
            min={0}
            max={1}
            step={0.01}
            size="small"
          />
        </Box>
        
        <Box sx={{ minWidth: 120 }}>
          <Typography variant="caption" gutterBottom>
            Max: {rescale.max ?? 'auto'}
          </Typography>
          <Slider
            value={rescale.max ?? 1}
            onChange={(_, value) => setRescale(prev => ({ ...prev, max: value as number }))}
            min={0}
            max={1}
            step={0.01}
            size="small"
          />
        </Box>
      </Stack>

      {/* Map */}
      <MapContainer
        ref={mapRef}
        height={height - 80}
        layers={layers}
        initialBounds={initialBounds}
        style={{ borderRadius: 8 }}
        // Pass the raster URL to MapContainer so it can use the titler server
        rasterUrl={rasterUrl}
        colormap={colormap}
        opacity={opacity}
        rescale={rescale}
      />

      {/* Legend */}
      {legend && (
        <Box sx={{ mt: 2 }}>
          <Legend {...effectiveLegend} />
        </Box>
      )}
    </Box>
  );
}
