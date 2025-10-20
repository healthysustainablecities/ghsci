import { FormControl, FormControlLabel, InputLabel, MenuItem, Radio, RadioGroup, Select, Stack, TextField, Typography } from '@mui/material';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import FileUploadInput from '../common/FileUploadInput';

interface PopulationFieldProps {
  formData?: any;
  onChange: (value: any) => void;
  schema?: any;
  formContext?: any;
}

export default function PopulationField({ formData, onChange, formContext, schema }: PopulationFieldProps) {
  // Use stable getter from formContext to avoid stale/undefined formData issues in RJSF
  const populationFromContext = typeof formContext?.getPopulationData === 'function' ? formContext.getPopulationData() : undefined;
  const effectiveFormData = formData || populationFromContext;
  const activeProject: string | undefined = formContext?.activeProject || undefined;
  const populationVersion: number | undefined = formContext?.populationVersion;

  // Helper to mark user interaction
  const markUserInteraction = useCallback(() => {
    userInteractedRef.current = true;
    if (formContext?.setUserInteracted) formContext.setUserInteracted();
  }, [formContext]);

  const [sourceType, setSourceType] = useState<'ghspop' | 'file'>('ghspop');
  const [year, setYear] = useState<number>(2025);
  const [resolution, setResolution] = useState<'3ss' | '9ss'>('3ss');
  const [rasterFile, setRasterFile] = useState<string>('');

  // Track user interaction to prevent onChange during initialization
  const userInteractedRef = useRef(false);

  // Initialize from formData (config file) - same pattern as RegionSelector
  useEffect(() => {
    if (!effectiveFormData) {
      return;
    }

    setSourceType(effectiveFormData.type || 'ghspop');
    setYear(effectiveFormData.year || 2025);
    setResolution(effectiveFormData.resolution || '3ss');
    setRasterFile(effectiveFormData.file || '');
  }, [effectiveFormData, populationVersion]);

  // Build settings value based on source type
  const settingsValue = useMemo(() => {
    if (sourceType === 'ghspop') {
      return { type: 'ghspop', year, resolution };
    } else {
      return { type: 'file', file: rasterFile };
    }
  }, [sourceType, year, resolution, rasterFile]);

  // Emit changes to RJSF only when settingsValue actually changes
  const prevSettingsValueRef = useRef<any>(null);
  useEffect(() => {
    const prevValue = prevSettingsValueRef.current;
    const currentValue = settingsValue;

    // Only emit if user interacted; prevents initial emit on mount
    if (prevValue === null || JSON.stringify(prevValue) !== JSON.stringify(currentValue)) {
      if (userInteractedRef.current) {
        prevSettingsValueRef.current = currentValue;
        onChange(currentValue);
      } else {
        // Update the ref even if we don't call onChange
        prevSettingsValueRef.current = currentValue;
      }
    }
  }, [settingsValue, onChange]);

  return (
    <Stack spacing={2}>
      {schema?.title && (
        <Typography variant="h6" component="h3" gutterBottom>
          {schema.title}
        </Typography>
      )}

      {/* Source type selector */}
      <FormControl component="fieldset">
        <RadioGroup
          row
          name="population-source-type"
          value={sourceType}
          onChange={(e) => {
            markUserInteraction();
            setSourceType(e.target.value as any);
          }}
        >
          <FormControlLabel value="file" control={<Radio size="small" />} label="File" />
          <FormControlLabel value="ghspop" control={<Radio size="small" />} label="GHSPOP" />

        </RadioGroup>
      </FormControl>

      {/* GHSPOP provider inputs */}
      {sourceType === 'ghspop' && (
        <Stack spacing={2}>
          <TextField
            label="Year"
            type="number"
            value={year}
            onChange={(e) => {
              markUserInteraction();
              setYear(Number(e.target.value));
            }}
            inputProps={{ min: 1970, max: 2025, step: 1 }}
            size="small"
            helperText="Reference year for GHSPOP population data"
          />
          <FormControl size="small">
            <InputLabel>Resolution</InputLabel>
            <Select
              value={resolution}
              onChange={(e) => {
                markUserInteraction();
                setResolution(e.target.value as '3ss' | '9ss');
              }}
              label="Resolution"
            >
              <MenuItem value="3ss">3 arc-seconds (~100m)</MenuItem>
              <MenuItem value="9ss">9 arc-seconds (~300m)</MenuItem>
            </Select>
          </FormControl>
        </Stack>
      )}

      {/* Custom file upload */}
      {sourceType === 'file' && (
        <FileUploadInput
          value={rasterFile}
          onChange={(v) => {
            markUserInteraction();
            setRasterFile(v);
          }}
          kind="population"
          accept=".tif,.tiff"
          allowedExtensions={['.tif', '.tiff']}
          label="Population Raster File"
          projectName={activeProject || ''}
          helperText="Upload a custom population density raster (GeoTIFF format)"
        />
      )}
    </Stack>
  );
}
