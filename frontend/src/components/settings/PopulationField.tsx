import { FormControl, FormControlLabel, InputLabel, MenuItem, Radio, RadioGroup, Select, Stack, TextField, Typography } from '@mui/material';
import { useCallback, useEffect, useMemo, useState } from 'react';
import FileUploadInput from '../common/FileUploadInput';

interface PopulationFieldProps {
  formData?: any;
  onChange: (value: any) => void;
  schema?: any;
  formContext?: any;
}

export default function PopulationField({ formData, onChange, formContext, schema }: PopulationFieldProps) {
  const activeProject: string | undefined = formContext?.activeProject || undefined;

  // Helper to mark user interaction
  const markUserInteraction = useCallback(() => {
    if (formContext?.setUserInteracted) formContext.setUserInteracted();
  }, [formContext]);

  const [sourceType, setSourceType] = useState<'ghspop' | 'custom_file'>(
    formData?.type || 'ghspop'
  );

  // State for GHSPOP provider
  const [year, setYear] = useState<number>(formData?.year || 2025);
  const [resolution, setResolution] = useState<'3ss' | '9ss'>(formData?.resolution || '3ss');

  // State for custom file
  const [rasterFile, setRasterFile] = useState<string>(formData?.raster_file || '');

  // Update state when formData changes (e.g., after API reload)
  useEffect(() => {
    if (formData) {
      setSourceType(formData.type || 'ghspop');
      setYear(formData.year || 2025);
      setResolution(formData.resolution || '3ss');
      setRasterFile(formData.raster_file || '');
    }
  }, [formData]);

  // Build settings value based on source type
  const settingsValue = useMemo(() => {
    if (sourceType === 'ghspop') {
      return { type: 'ghspop', year, resolution };
    } else {
      return { type: 'custom_file', raster_file: rasterFile };
    }
  }, [sourceType, year, resolution, rasterFile]);

  // Emit changes to RJSF
  useEffect(() => {
    onChange(settingsValue);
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
          <FormControlLabel value="ghspop" control={<Radio size="small" />} label="GHSPOP" />
          <FormControlLabel value="custom_file" control={<Radio size="small" />} label="Custom File" />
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
      {sourceType === 'custom_file' && (
        <FileUploadInput
          value={rasterFile}
          onChange={(v) => {
            markUserInteraction();
            setRasterFile(v);
          }}
          kind="population"
          accept=".tif,.tiff"
          label="Population Raster File"
          projectName={activeProject || ''}
          helperText="Upload a custom population density raster (GeoTIFF format)"
        />
      )}
    </Stack>
  );
}
