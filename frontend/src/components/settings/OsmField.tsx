import {
    FormControl,
    FormControlLabel,
    Radio,
    RadioGroup,
    Stack,
    TextField,
    Typography
} from '@mui/material';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import FileUploadInput from '../common/FileUploadInput';

// rjsf custom field signature (loose typing to avoid pulling rjsf types)
interface RjsfFieldProps {
  formData?: any;
  onChange: (value: any) => void;
  uiSchema?: any;
  schema?: any;
  formContext?: any;
}

export default function OsmField({ formData, onChange, formContext, schema }: RjsfFieldProps) {
  // Use stable getter from formContext to avoid stale/undefined formData issues in RJSF
  const osmFromContext = typeof formContext?.getOsmData === 'function' ? formContext.getOsmData() : undefined;
  const effectiveFormData = formData || osmFromContext;
  const activeProject: string | undefined = formContext?.activeProject || undefined;
  const osmVersion: number | undefined = formContext?.osmVersion;

  const [type, setType] = useState<'file' | 'overpass'>('file');
  const [osmFile, setOsmFile] = useState<string>('');
  const [placeName, setPlaceName] = useState<string>('');
  const userInteractedRef = useRef(false);
  const isInitializingRef = useRef(false);

  // Helper to mark user interaction and call onChange
  const markUserInteraction = useCallback(() => {
    userInteractedRef.current = true;
    if (formContext?.setUserInteracted) formContext.setUserInteracted();
  }, [formContext]);

  // Initialize state from formData
  useEffect(() => {
    if (!effectiveFormData) {
      return;
    }

    setType(effectiveFormData.type || 'file');

    // Initialize based on type
    if (effectiveFormData.type === 'file' && typeof effectiveFormData.file === 'string') {
      setOsmFile(effectiveFormData.file);
    } else if (effectiveFormData.type === 'overpass' && typeof effectiveFormData.place === 'string') {
      setPlaceName(effectiveFormData.place);
    }
  }, [effectiveFormData]);

  // Build settings value based on type
  const settingsValue = useMemo(() => {
    if (type === 'file') {
      const file = (osmFile || '').trim();
      const obj: any = { type };
      if (file.length > 0) obj.file = file;
      return obj;
    }
    if (type === 'overpass') {
      const place = (placeName || '').trim();
      const obj: any = { type };
      if (place.length > 0) obj.place = place;
      return obj;
    }
    return { type };
  }, [type, osmFile, placeName]);

  // Emit changes to RJSF (only if user has interacted)
  useEffect(() => {
    if (!userInteractedRef.current) return;

    const current = effectiveFormData ?? {};
    const next = settingsValue ?? {};
    // Compare only the osm-relevant subset to avoid JSON noise
    const pick = (v: any) => ({
      type: v?.type,
      file: v?.file,
      place: v?.place,
    });
    const equal = JSON.stringify(pick(current)) === JSON.stringify(pick(next));
    // Only emit if user interacted; prevents initial emit on mount
    if (!equal) {
      onChange(next);
    }
  }, [settingsValue, onChange, effectiveFormData]);

  const handleFileUpload = (filePath: string) => {
    markUserInteraction();
    setOsmFile(filePath);
  };

  const handleFileClear = () => {
    markUserInteraction();
    setOsmFile('');
  };

  const handlePlaceChange = (value: string) => {
    markUserInteraction();
    setPlaceName(value);
  };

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
          name="osm-type"
          value={type}
          onChange={(e) => {
            markUserInteraction();
            setType(e.target.value as any);
          }}
        >
          <FormControlLabel value="file" control={<Radio size="small" />} label="File" />
          <FormControlLabel value="overpass" control={<Radio size="small" />} label="Overpass" />
        </RadioGroup>
      </FormControl>

      {type === 'file' && (
        <FileUploadInput
          value={osmFile}
          onUpload={handleFileUpload}
          onClear={handleFileClear}
          allowedExtensions={['.pbf', '.osm.pbf']}
          maxSizeBytes={500 * 1024 * 1024} // 500MB
          projectName={activeProject || ''}
          placeholder="Drop OSM extract file here or click to select"
          helperText="Upload a PBF format OSM extract file"
        />
      )}

      {type === 'overpass' && (
        <TextField
          fullWidth
          label="Place Name"
          value={placeName}
          onChange={(e) => handlePlaceChange(e.target.value)}
          placeholder="e.g., Las Palmas, Spain"
          helperText="Enter a place name for Overpass API query"
          size="small"
        />
      )}
    </Stack>
  );
}
