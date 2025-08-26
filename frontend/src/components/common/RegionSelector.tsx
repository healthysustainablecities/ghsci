import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert,
  Box,
  Button,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogContentText,
  DialogTitle,
  Grid,
  InputAdornment,
  Stack,
  Tab,
  Tabs,
  TextField,
} from '@mui/material';
import Autocomplete from '@mui/material/Autocomplete';
import CloudUploadIcon from '@mui/icons-material/CloudUpload';
import EditIcon from '@mui/icons-material/Edit';
import MapContainer from '@/spatial/components/MapContainer';
import { searchPlacesWithFallback, toGeoJsonFeature, type ProcessedPlace } from '@/services/nominatim';
import type { Feature, FeatureCollection, Polygon, MultiPolygon } from 'geojson';
import type { GeographicExtent } from '@/types/geographic';
import Logger from '@/utils/logger';

// Types
type Bounds = [number, number, number, number];
type Mode = 'place' | 'bbox' | 'polygon';

interface RegionSelectorProps {
  initialMode?: Mode;
  initialBounds?: Bounds;
  initialPolygon?: Feature<Polygon | MultiPolygon> | null;
  onChange?: (region: GeographicExtent) => void;
  // Size customization props
  textFieldSize?: 'small' | 'medium';
  buttonSize?: 'small' | 'medium' | 'large';
  spacing?: number;
}

// Constants
const DEBOUNCE_DELAY = 350;
const NOMINATIM_LIMIT = 15;

// Utility functions
const isCompleteBounds = (bounds?: Bounds): bounds is Bounds => {
  if (!bounds) return false;
  const [minX, minY, maxX, maxY] = bounds;
  return [minX, minY, maxX, maxY].every(Number.isFinite) && minX < maxX && minY < maxY;
};

const extractBoundsFromGeometry = (geometry: Polygon | MultiPolygon): Bounds => {
  const coords = geometry.type === 'Polygon' 
    ? geometry.coordinates[0] 
    : geometry.coordinates[0][0];
  
  const xs = coords.map(c => c[0]);
  const ys = coords.map(c => c[1]);
  
  return [
    Math.min(...xs),
    Math.min(...ys),
    Math.max(...xs),
    Math.max(...ys),
  ];
};

const createBboxFeatureCollection = (bounds: Bounds): FeatureCollection => ({
  type: 'FeatureCollection',
  features: [{
    type: 'Feature',
    geometry: {
      type: 'Polygon',
      coordinates: [[
        [bounds[0], bounds[1]],
        [bounds[2], bounds[1]],
        [bounds[2], bounds[3]],
        [bounds[0], bounds[3]],
        [bounds[0], bounds[1]],
      ]],
    },
    properties: {},
  }],
});

// Bounds field configuration
const BOUNDS_FIELDS = [
  { key: 'minX', idx: 0, label: 'West (min lon)', min: -180, max: 180 },
  { key: 'minY', idx: 1, label: 'South (min lat)', min: -90, max: 90 },
  { key: 'maxX', idx: 2, label: 'East (max lon)', min: -180, max: 180 },
  { key: 'maxY', idx: 3, label: 'North (max lat)', min: -90, max: 90 },
] as const;

export default function RegionSelector({
  initialMode = 'place',
  initialBounds,
  initialPolygon,
  onChange,
  textFieldSize = 'small',
  buttonSize = 'medium',
  spacing = 3,
}: RegionSelectorProps) {
  // State
  const [mode, setMode] = useState<Mode>(initialMode);
  const [placeQuery, setPlaceQuery] = useState('');
  const [placeResult, setPlaceResult] = useState<ProcessedPlace | null>(null);
  const [placeOptions, setPlaceOptions] = useState<ProcessedPlace[]>([]);
  const [placeLoading, setPlaceLoading] = useState(false);
  const [bbox, setBbox] = useState<Bounds | undefined>(initialBounds);
  const [bboxDraft, setBboxDraft] = useState<Array<number | undefined>>(
    initialBounds || [undefined, undefined, undefined, undefined]
  );
  const [polygon, setPolygon] = useState<Feature<Polygon | MultiPolygon> | null>(initialPolygon || null);
  const [error, setError] = useState<string | null>(null);
  const [crsCode, setCrsCode] = useState<string>('4326');
  const [textModalOpen, setTextModalOpen] = useState(false);
  const [geojsonText, setGeojsonText] = useState('');

  // Refs
  const placeDebounce = useRef<number | null>(null);

  // Computed values
  const geometry = useMemo(() => {
    if (polygon) return polygon;
    if (placeResult) return toGeoJsonFeature(placeResult);
    return null;
  }, [polygon, placeResult]);

  // Map rendering is delegated to MapContainer

  // Notify parent of changes - use separate useEffects to avoid circular dependencies
  useEffect(() => {
    if (!onChange || !geometry) return;
    
    const bounds = extractBoundsFromGeometry(geometry.geometry);
    onChange({
      place: (geometry.properties as { name?: string } | undefined)?.name,
      crs: 'EPSG:4326',
      bounds,
      geometry,
      description: `Polygon geometry with ${geometry.geometry.type} type`,
    });
  }, [geometry, onChange]);

  useEffect(() => {
    if (!onChange || mode !== 'bbox' || !isCompleteBounds(bbox)) return;
    
    onChange({
      crs: `EPSG:${crsCode || '4326'}`,
      bounds: bbox,
      description: 'Bounding box coordinates',
    });
  }, [bbox, mode, crsCode, onChange]);

  useEffect(() => {
    if (!onChange || !placeResult) return;
    
    // When a place is selected, we should emit the same data structure as geometry
    // This ensures consistency and provides bounds/geometry data
    const bounds = extractBoundsFromGeometry(placeResult.feature.geometry as Polygon | MultiPolygon);
    onChange({
      place: placeResult.displayName,
      crs: 'EPSG:4326',
      bounds,
      geometry: toGeoJsonFeature(placeResult),
      description: `Selected place: ${placeResult.displayName}`,
    });
  }, [placeResult, onChange]);

  // Place search is driven by debounced Autocomplete below

  // Debounced place search using the new Nominatim service
  useEffect(() => {
    if (placeDebounce.current) window.clearTimeout(placeDebounce.current);
    
    if (!placeQuery.trim()) {
      setPlaceOptions([]);
      return;
    }

    placeDebounce.current = window.setTimeout(async () => {
      try {
        setPlaceLoading(true);
        
        if (import.meta.env.DEV) {
          // Use Logger for search debugging
          // Logger.debug('Searching for places', { query: placeQuery });
        }
        
        const result = await searchPlacesWithFallback(placeQuery, {
          limit: NOMINATIM_LIMIT,
          acceptLanguage: 'en,it,es,fr,de'
        });
        
        if (import.meta.env.DEV) {
          // Logger for development debugging
          // Logger.debug('Search result', {
          //   places: result.places,
          //   usedFallback: result.usedFallback,
          //   errors: result.errors
          // });
        }
        
        setPlaceOptions(result.places);
      } catch (error) {
        if (import.meta.env.DEV) {
          Logger.error('Place search failed', error instanceof Error ? error : new Error(String(error)));
        }
        setPlaceOptions([]);
      } finally {
        setPlaceLoading(false);
      }
    }, DEBOUNCE_DELAY);

    return () => {
      if (placeDebounce.current) window.clearTimeout(placeDebounce.current);
    };
  }, [placeQuery]);

  // Event handlers
  const handleFileUpload = useCallback(async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;

    try {
      const text = await file.text();
      const obj = JSON.parse(text);
      const feat: Feature<Polygon | MultiPolygon> = obj.type === 'Feature' ? obj : obj.features?.[0];
      
      if (!feat || (feat.geometry.type !== 'Polygon' && feat.geometry.type !== 'MultiPolygon')) {
        throw new Error('File must contain a Polygon or MultiPolygon feature');
      }
      
      setPolygon(feat);
      setError(null);
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Invalid GeoJSON';
      setError(message);
    }
  }, []);

  const handleBboxChange = useCallback((idx: number, value: string) => {
    const nextDraft = [...bboxDraft];
    
    if (value === '') {
      nextDraft[idx] = undefined;
    } else {
      const num = Number(value);
      nextDraft[idx] = Number.isFinite(num) ? num : undefined;
    }
    
    setBboxDraft(nextDraft);
    
    const complete = nextDraft.every((n) => typeof n === 'number' && Number.isFinite(n)) &&
      (nextDraft[0] as number) < (nextDraft[2] as number) &&
      (nextDraft[1] as number) < (nextDraft[3] as number);
    
    setBbox(complete ? (nextDraft as Bounds) : undefined);
  }, [bboxDraft]);

  const handleTextModalSubmit = useCallback(() => {
    try {
      if (!geojsonText.trim()) {
        setError('Please enter GeoJSON data');
        return;
      }
      
      const obj = JSON.parse(geojsonText);
      const feat: Feature<Polygon | MultiPolygon> = obj.type === 'Feature' ? obj : obj.features?.[0];
      
      if (!feat || (feat.geometry.type !== 'Polygon' && feat.geometry.type !== 'MultiPolygon')) {
        throw new Error('Must contain a Polygon or MultiPolygon feature');
      }
      
      setPolygon(feat);
      setError(null);
      setTextModalOpen(false);
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Invalid GeoJSON';
      setError(message);
    }
  }, [geojsonText]);

  const handlePlaceSelect = useCallback((value: ProcessedPlace | null) => {
    if (value) {
      setPlaceResult(value);
      setPlaceQuery(value.displayName);
    } else {
      setPlaceResult(null);
      setPlaceQuery('');
    }
  }, []);

  // Render functions
  const renderPlaceTab = () => (
    <Stack spacing={spacing}>
      <Autocomplete
        fullWidth
        options={placeOptions}
        loading={placeLoading}
        getOptionLabel={(option) => option.displayName}
        isOptionEqualToValue={(a, b) => {
          // Use OSM ID if available, otherwise compare display names
          return (a.osmId && b.osmId && a.osmId === b.osmId) || a.displayName === b.displayName;
        }}
        value={placeResult}
        inputValue={placeQuery}
        onInputChange={(_, v) => setPlaceQuery(v)}
        forcePopupIcon={false}
        clearOnEscape
        onChange={(_, value) => handlePlaceSelect(value)}
        renderInput={(params) => (
          <TextField
            {...params}
            label="Search for a place"
            size={textFieldSize}
            variant="outlined"
            fullWidth
            slotProps={{
              input: {
                ...params.InputProps,
                endAdornment: (
                  <>
                    {placeLoading ? <CircularProgress color="inherit" size={20} /> : null}
                    {params.InputProps?.endAdornment}
                  </>
                ),
              },
            }}
          />
        )}
      />
    </Stack>
  );

  const renderBoundsTab = () => (
    <Stack spacing={spacing}>
      <Grid container spacing={2}>
        {BOUNDS_FIELDS.map((field) => {
          const value = bboxDraft[field.idx];
          const isNumber = typeof value === 'number' && Number.isFinite(value);
          const outOfRange = isNumber ? (value! < field.min || value! > field.max) : false;
          
          // Cross-validation logic
          const minVal = bboxDraft[field.idx % 2 === 0 ? field.idx : field.idx - 1];
          const maxVal = bboxDraft[field.idx % 2 === 0 ? field.idx + 2 : field.idx];
          const crossInvalid = typeof minVal === 'number' && typeof maxVal === 'number'
            ? (field.idx === 0 || field.idx === 2)
              ? (bboxDraft[0] as number) >= (bboxDraft[2] as number)
              : (bboxDraft[1] as number) >= (bboxDraft[3] as number)
            : false;
          
          const error = outOfRange || crossInvalid;
          
          return (
            <Grid size={{ xs: 12, sm: 6, md: 3, lg: 3 }} key={field.key}>
              <TextField
                required
                label={field.label}
                type="number"
                size={textFieldSize}
                variant="outlined"
                fullWidth
                value={isNumber ? value : ''}
                error={error}
                slotProps={{
                  htmlInput: {
                    step: '0.0001',
                    min: field.min,
                    max: field.max,
                  },
                }}
                onChange={(e) => handleBboxChange(field.idx, e.target.value)}
              />
            </Grid>
          );
        })}
        
        <Grid size={{ xs: 12, sm: 6, md: 3, lg: 3 }}>
          <TextField
            required
            size={textFieldSize}
            variant="outlined"
            fullWidth
            label="CRS"
            value={crsCode}
            onChange={(e) => setCrsCode(e.target.value.replace(/[^0-9]/g, ''))}
            slotProps={{
              input: {
                startAdornment: (
                  <InputAdornment position="start">EPSG:</InputAdornment>
                ),
              },
            }}
          />
        </Grid>
      </Grid>
    </Stack>
  );

  const renderPolygonTab = () => (
    <Stack spacing={spacing}>
      <Stack direction="row" sx={{ flexWrap: 'wrap', gap: 2 }}>
        <Button
          variant="outlined"
          component="label"
          sx={{ minWidth: 200, flex: 1 }}
          startIcon={<CloudUploadIcon />}
          size={buttonSize}
        >
          Upload GeoJSON
          <input
            hidden
            type="file"
            accept=".json,.geojson,application/geo+json,application/json"
            onChange={handleFileUpload}
          />
        </Button>
        <Button
          variant="outlined"
          sx={{ minWidth: 200, flex: 1 }}
          startIcon={<EditIcon />}
          size={buttonSize}
          onClick={() => setTextModalOpen(true)}
        >
          Edit as Text
        </Button>
      </Stack>
    </Stack>
  );

  return (
    <>
      <Stack spacing={spacing}>
        <Stack spacing={spacing}>
          <Tabs value={mode} onChange={(_, v) => setMode(v)} variant="fullWidth">
            <Tab label="Place" value="place" />
            <Tab label="Bounds" value="bbox" />
            <Tab label="Polygon" value="polygon" />
          </Tabs>
          
          <Box sx={{ mt: 1 }}>
            {mode === 'place' && renderPlaceTab()}
            {mode === 'bbox' && renderBoundsTab()}
            {mode === 'polygon' && renderPolygonTab()}
            
            {error && (
              <Alert severity="error" sx={{ mt: 2 }}>
                {error}
              </Alert>
            )}
          </Box>
        </Stack>

        <Stack>
          <MapContainer
            interactions={{ scrollZoom: false }}
            height={300}
            geometry={geometry || (mode === 'bbox' && isCompleteBounds(bbox) ? createBboxFeatureCollection(bbox) : null)}
          />
        </Stack>
      </Stack>

      {/* GeoJSON Text Editor Modal */}
      <Dialog
        open={textModalOpen}
        onClose={() => setTextModalOpen(false)}
        maxWidth="md"
        fullWidth
      >
        <DialogTitle>
          Edit GeoJSON
          <DialogContentText variant="body2" sx={{ mt: 1, fontWeight: 'normal' }}>
            Paste or edit your GeoJSON data. Must contain a valid Polygon or MultiPolygon feature.
          </DialogContentText>
        </DialogTitle>
        
        <DialogContent>
          <TextField
            multiline
            rows={12}
            fullWidth
            variant="outlined"
            size={textFieldSize}
            placeholder='{"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]}}'
            value={geojsonText}
            onChange={(e) => setGeojsonText(e.target.value)}
            slotProps={{
              input: {
                style: { fontFamily: 'monospace', fontSize: '14px' }
              }
            }}
          />
        </DialogContent>
        
        <DialogActions>
          <Button 
            onClick={() => setTextModalOpen(false)}
            size={buttonSize}
            variant="outlined"
          >
            Cancel
          </Button>
          <Button 
            onClick={handleTextModalSubmit} 
            variant="contained"
            size={buttonSize}
          >
            Load Polygon
          </Button>
        </DialogActions>
      </Dialog>
    </>
  );
}


