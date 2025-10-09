import { convertToProcessedPlaces, usePlaceDetails, useSearchPlaces, type ProcessedPlace } from '@/services/geocoding';
import { FormControl, FormControlLabel, Radio, RadioGroup, Stack, Typography } from '@mui/material';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import BoundsMode from './modes/BoundsMode';
import PlaceNameMode from './modes/PlaceNameMode';
import PolygonFileMode from './modes/PolygonFileMode';

type Bounds = [number, number, number, number];

// rjsf custom field signature (loose typing to avoid pulling rjsf types)
interface RjsfFieldProps {
  formData?: any;
  onChange: (value: any) => void;
  uiSchema?: any;
  schema?: any;
  formContext?: any;
}

export default function RegionSelector({ formData, onChange, formContext, schema }: RjsfFieldProps) {
  // Use stable getter from formContext to avoid stale/undefined formData issues in RJSF
  const regionFromContext = typeof formContext?.getRegionData === 'function' ? formContext.getRegionData() : undefined;
  const effectiveFormData = formData || regionFromContext;
  const activeProject: string | undefined = formContext?.activeProject || undefined;
  const regionVersion: number | undefined = formContext?.regionVersion;


  const [type, setType] = useState<'bounds' | 'polygon_file' | 'place_name'>('place_name');
  const [polygonPath, setPolygonPath] = useState<string>('');
  const [placeQuery, setPlaceQuery] = useState<string>('');
  const [placeOptions, setPlaceOptions] = useState<ProcessedPlace[]>([]);
  const [placeResult, setPlaceResult] = useState<ProcessedPlace | null>(null);
  const [bounds, setBounds] = useState<Bounds | undefined>(undefined);
  const userInteractedRef = useRef(false);
  const isInitializingRef = useRef(false);
  // Store the initialized place name to prevent duplicate initialization
  const initializedPlaceNameRef = useRef<string | null>(null);

  // Helper to mark user interaction and call onChange
  const markUserInteraction = useCallback(() => {
    userInteractedRef.current = true;
    if (formContext?.setUserInteracted) formContext.setUserInteracted();
  }, [formContext]);
  const [crs, setCrs] = useState<string>('EPSG:4326');
  const [bboxDraft, setBboxDraft] = useState<Array<number | undefined>>([undefined, undefined, undefined, undefined]);

  // Default bounds for Turin, Italy (approximate): [minLon, minLat, maxLon, maxLat]
  const DEFAULT_TURIN_BOUNDS: Bounds = [7.58, 45.00, 7.75, 45.12];


  // Get place details for selected place to get polygon geometry
  const selectedPlaceOsmId = placeResult?.osmId;
  const { data: placeDetails, isLoading: detailsLoading } = usePlaceDetails(selectedPlaceOsmId, !!selectedPlaceOsmId);


  // Initialize from formData (config file)
  useEffect(() => {
    if (!effectiveFormData) {
      return;
    }

    setType(effectiveFormData.type || 'place_name');

    // Initialize based on type
    if (effectiveFormData.type === 'place_name' && typeof effectiveFormData.place_name === 'string') {
      const placeName = effectiveFormData.place_name.trim();
      // Initialize once per distinct place name
      if (placeName && initializedPlaceNameRef.current !== placeName) {
        initializedPlaceNameRef.current = placeName;
        isInitializingRef.current = true;
        setPlaceQuery(placeName);
      }
    } else {
      if (effectiveFormData.type === 'bounds' && Array.isArray(effectiveFormData.bounds)) {
        setBounds(effectiveFormData.bounds as Bounds);
        setBboxDraft(effectiveFormData.bounds as Bounds);
        if (typeof effectiveFormData.crs === 'string') {
          setCrs(effectiveFormData.crs);
        }
      } else if (effectiveFormData.type === 'polygon_file' && typeof effectiveFormData.polygon_file === 'string') {
        setPolygonPath(effectiveFormData.polygon_file);
      }
    }
  }, [effectiveFormData, regionVersion]);


  const handleBboxChange = useCallback((idx: number, value: string) => {
    setBboxDraft((prev) => {
      const next = [...prev];
      const num = value === '' ? undefined : Number(value);
      next[idx] = Number.isFinite(num as number) ? (num as number) : undefined;
      // If all four numbers are present, commit to bounds
      if (next.every((v) => typeof v === 'number')) {
        setBounds(next as Bounds);
      }
      return next;
    });
  }, []);

  const handleCrsChange = useCallback((value: string) => {
    setCrs(value);
  }, []);

  // Compute the settings value to emit to rjsf
  const settingsValue = useMemo(() => {
    if (type === 'polygon_file') {
      const path = (polygonPath || '').trim();
      const obj: any = { type };
      if (path.length > 0) obj.polygon_file = path;
      return obj;
    }
    if (type === 'place_name') {
      const name = (placeResult?.displayName || '').trim();
      const obj: any = { type };
      if (name.length > 0) obj.place_name = name;
      return obj;
    }
    // bounds mode: only emit bounds if present; include crs only if present in formData or bounds exist
    const obj: any = { type };
    if (Array.isArray(bounds)) obj.bounds = bounds;
    const hasIncomingCrs = typeof effectiveFormData?.crs === 'string' && (effectiveFormData!.crs as string).length > 0;
    if (hasIncomingCrs || Array.isArray(bounds)) obj.crs = (crs || 'EPSG:4326');
    return obj;
  }, [type, polygonPath, placeResult, bounds, crs, effectiveFormData]);

  // Emit to rjsf when our derived value changes, but guard against redundant updates
  const skipNextEmitRef = useRef(false);

  useEffect(() => {
    // After formData updates from parent, skip one emission to avoid ping-pong
    skipNextEmitRef.current = true;
  }, [effectiveFormData]);

  useEffect(() => {
    if (skipNextEmitRef.current) {
      skipNextEmitRef.current = false;
      return;
    }
    const current = effectiveFormData ?? {};
    const next = settingsValue ?? {};
    // Compare only the region-relevant subset to avoid JSON noise
    const pick = (v: any) => ({
      type: v?.type,
      polygon_file: v?.polygon_file,
      place_name: v?.place_name,
      bounds: Array.isArray(v?.bounds) ? v.bounds : undefined,
      crs: v?.crs,
    });
    const equal = JSON.stringify(pick(current)) === JSON.stringify(pick(next));
    // Only emit if user interacted; prevents initial emit on mount
    if (!equal && userInteractedRef.current) {
      onChange(settingsValue);
    }
  }, [settingsValue, onChange, effectiveFormData]);

  // Track if we've already updated placeResult with details to avoid infinite loop
  const hasUpdatedPlaceResultRef = useRef<string | null>(null);

  // Geocoding hooks with optimized caching
  const shouldSearchPlaces = type === 'place_name' && placeQuery.trim().length >= 4;
  const {
    data: searchResponse,
    isLoading: searchLoading
  } = useSearchPlaces({
    q: placeQuery,
    limit: 5,
    enabled: shouldSearchPlaces
  });

  // Convert search results to ProcessedPlace format
  const placeOptionsFromHook = useMemo(() => {
    if (!searchResponse) return [];
    return convertToProcessedPlaces(searchResponse);
  }, [searchResponse]);

  // Process place options from geocoding hook and handle auto-selection during init
  useEffect(() => {
    if (type !== 'place_name') {
      setPlaceOptions([]);
      return;
    }

    // Deduplicate
    const seen = new Set<string>();
    const deduped = placeOptionsFromHook.filter((p) => {
      const key = p.osmId || p.displayName;
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    });
    setPlaceOptions(deduped);

    // Auto-select first result when initializing from config
    if (isInitializingRef.current && deduped.length > 0 && !placeResult) {
      setPlaceResult(deduped[0]);
      isInitializingRef.current = false;
    }
  }, [type, placeOptionsFromHook, placeResult]);

  // Update placeResult with polygon geometry when details are loaded
  useEffect(() => {
    if (placeDetails && placeResult && placeResult.osmId && hasUpdatedPlaceResultRef.current !== placeResult.osmId) {
      // Only update if we haven't already updated this place
      const updatedPlaceResult = {
        ...placeResult,
        feature: placeDetails.feature,
        hasPolygon: (placeDetails.feature as any)?.geometry?.type === 'Polygon' || (placeDetails.feature as any)?.geometry?.type === 'MultiPolygon'
      };
      setPlaceResult(updatedPlaceResult);


      hasUpdatedPlaceResultRef.current = placeResult.osmId;
    }
  }, [placeDetails, placeResult]);

  // Extract bounds from place result when available
  useEffect(() => {
    if (placeResult?.feature?.bbox && Array.isArray(placeResult.feature.bbox) && placeResult.feature.bbox.length === 4) {
      const bbox = placeResult.feature.bbox as Bounds;
      setBounds(bbox);
      setBboxDraft(bbox);
    }
  }, [placeResult]);

  // When switching to bounds mode with no current bounds, seed draft (UI only) with Turin defaults
  useEffect(() => {
    if (type !== 'bounds') return;
    const hasBounds = Array.isArray(bounds) && bounds.length === 4 && bounds.every((v) => typeof v === 'number');
    if (!hasBounds) {
      setBboxDraft([...DEFAULT_TURIN_BOUNDS]);
      if (!crs) setCrs('EPSG:4326');
    }
  }, [type]);

  return (
    <Stack spacing={2}>
      {schema?.title && (
        <Typography variant="h6" component="h3" gutterBottom>
          {schema.title}
        </Typography>
      )}

      <FormControl component="fieldset">
        <RadioGroup
          row
          name="region-type"
          value={type}
          onChange={(e) => {
            markUserInteraction();
            setType(e.target.value as any);
          }}
        >
          <FormControlLabel value="place_name" control={<Radio size="small" />} label="Place" />
          <FormControlLabel value="bounds" control={<Radio size="small" />} label="Bounds" />
          <FormControlLabel value="polygon_file" control={<Radio size="small" />} label="File" />
        </RadioGroup>
      </FormControl>

      {type === 'place_name' && (
        <PlaceNameMode
          placeQuery={placeQuery}
          placeResult={placeResult}
          placeOptions={placeOptions}
          searchLoading={searchLoading}
          detailsLoading={detailsLoading}
          onQueryChange={(v) => {
            // Ignore Autocomplete's initial empty onInputChange during initialization
            if (isInitializingRef.current && (v ?? '') === '') return;
            markUserInteraction();
            setPlaceQuery(v);
          }}
          onPlaceSelect={(sel) => {
            markUserInteraction();
            setPlaceResult(sel);
            hasUpdatedPlaceResultRef.current = null;
          }}
        />
      )}


      {type === 'bounds' && (
        <BoundsMode
          bounds={bounds}
          bboxDraft={bboxDraft}
          crs={crs}
          onBboxChange={(idx, v) => {
            markUserInteraction();
            handleBboxChange(idx, v);
          }}
          onCrsChange={(v) => {
            markUserInteraction();
            handleCrsChange(v.startsWith('EPSG:') ? v : `EPSG:${v}`);
          }}
        />
      )}

      {type === 'polygon_file' && (
        <PolygonFileMode
          polygonPath={polygonPath}
          activeProject={activeProject || ''}
          onPathChange={(v) => {
            markUserInteraction();
            setPolygonPath(v);
          }}
        />
      )}
    </Stack>
  );
}
