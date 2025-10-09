import { convertToProcessedPlaces, toGeoJsonFeature, useSearchPlaces, type ProcessedPlace } from '@/services/geocoding';
// Map rendering handled by RegionPreviewMap
import type { GeographicExtent } from '@/types/geographic';
import Logger from '@/utils/logger';
import {
    Alert,
    Box,
    Stack,
} from '@mui/material';
// Autocomplete moved into PlaceNameInput
import type { Feature, FeatureCollection, MultiPolygon, Polygon } from 'geojson';
import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import BoundsEditor from './region/BoundsEditor';
import PlaceNameInput from './region/PlaceNameInput';
import PolygonPreviewLoader from './region/PolygonPreviewLoader';
import RegionPreviewMap from './region/RegionPreviewMap';
import RegionTypeToggle from './region/RegionTypeToggle';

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
const DEBOUNCE_DELAY = 500; // Increased from 350ms to 500ms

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
// Bounds fields now defined in BoundsEditor

const RegionSelector = memo(function RegionSelector({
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
  // Polygon text modal & text moved into PolygonPreviewLoader

  // Refs
  const placeDebounce = useRef<number | null>(null);

  // Orval-based geocoding search
  const shouldSearch = placeQuery.trim().length >= 4; // Increased from 3 to 4 characters
  const { data: searchResponse, isLoading: hookLoading } = useSearchPlaces({ q: placeQuery, limit: 15, enabled: shouldSearch });

  // Computed values
  const geometry = useMemo(() => {
    // Prefer geometry from the active mode to avoid stale preview from previous modes
    if (mode === 'polygon' && polygon) return polygon;
    if (mode === 'place' && placeResult) return toGeoJsonFeature(placeResult);
    return null;
  }, [mode, polygon, placeResult]);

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

  // Debounced user input to avoid spamming keystrokes to the hook
  useEffect(() => {
    if (placeDebounce.current) window.clearTimeout(placeDebounce.current);

    if (!placeQuery.trim()) {
      setPlaceOptions([]);
      return;
    }

    placeDebounce.current = window.setTimeout(() => {
      try {
        setPlaceLoading(true);
        const places = searchResponse ? convertToProcessedPlaces(searchResponse) : [];
        setPlaceOptions(places);
      } catch (e) {
        if (import.meta.env.DEV) Logger.error('Place search failed', e instanceof Error ? e : new Error(String(e)));
        setPlaceOptions([]);
      } finally {
        setPlaceLoading(false);
      }
    }, DEBOUNCE_DELAY);

    return () => {
      if (placeDebounce.current) window.clearTimeout(placeDebounce.current);
    };
  }, [placeQuery, searchResponse]);

  // Event handlers
  // File upload moved into PolygonPreviewLoader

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

  // Text modal submit moved into PolygonPreviewLoader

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
      <PlaceNameInput
        value={placeResult}
        inputValue={placeQuery}
        onInputChange={setPlaceQuery}
        options={placeOptions}
        loading={placeLoading || hookLoading}
        onChange={handlePlaceSelect}
        textFieldSize={textFieldSize}
      />
    </Stack>
  );

  const renderBoundsTab = () => (
    <Stack spacing={spacing}>
      <BoundsEditor
        bboxDraft={bboxDraft}
        onBboxChange={handleBboxChange}
        crsCode={crsCode}
        onCrsChange={(v) => setCrsCode(v.replace(/[^0-9]/g, ''))}
        textFieldSize={textFieldSize}
      />
    </Stack>
  );

  const renderPolygonTab = () => (
    <Stack spacing={spacing}>
      <PolygonPreviewLoader
        buttonSize={buttonSize}
        spacing={spacing}
        onPolygonChange={(feat, err) => {
          if (feat) {
            setPolygon(feat);
            setError(null);
          } else {
            setPolygon(null);
            setError(err);
          }
        }}
      />
    </Stack>
  );

  return (
    <>
      <Stack spacing={spacing}>
        <Stack spacing={spacing}>
          <RegionTypeToggle value={mode} onChange={setMode} />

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
          <RegionPreviewMap
            height={300}
            geometry={geometry}
            bboxGeometry={mode === 'bbox' && isCompleteBounds(bbox) ? createBboxFeatureCollection(bbox) : null}
          />
        </Stack>
      </Stack>

      {/* Polygon text modal moved into PolygonPreviewLoader */}
    </>
  );
});

export default RegionSelector;
