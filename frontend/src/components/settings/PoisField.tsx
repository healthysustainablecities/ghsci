import {
    Stack,
    Typography
} from '@mui/material';
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import FileUploadInput from '../common/FileUploadInput';

interface PoisFieldProps {
  formData?: any;
  onChange: (value: any) => void;
  uiSchema?: any;
  schema?: any;
  formContext?: {
    activeProject?: string;
    setUserInteracted?: () => void;
  };
}

export const PoisField: React.FC<PoisFieldProps> = ({
  formData,
  onChange,
  formContext,
  schema,
}) => {
  const activeProject = formContext?.activeProject;

  // Helper to mark user interaction
  const markUserInteraction = useCallback(() => {
    userInteractedRef.current = true;
    if (formContext?.setUserInteracted) formContext.setUserInteracted();
  }, [formContext]);

  // State for POIs file
  const [poisFile, setPoisFile] = useState<string>('');

  // Track user interaction to prevent onChange during initialization
  const userInteractedRef = useRef(false);

  // Initialize from formData (config file) - same pattern as RegionSelector
  useEffect(() => {
    if (!formData) {
      return;
    }

    setPoisFile(formData.file || '');
  }, [formData]);

  // Build settings value
  const settingsValue = useMemo(() => {
    return { type: 'file', file: poisFile };
  }, [poisFile]);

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

      <FileUploadInput
        value={poisFile}
        onChange={(value) => {
          markUserInteraction();
          setPoisFile(value);
        }}
        kind="pois"
        allowedExtensions={['.csv']}
        maxSizeBytes={10 * 1024 * 1024} // 10MB
        projectName={activeProject || ''}
        label="POI Definition File"
        helperText="Upload a CSV file defining Points of Interest categories and tags"
      />
    </Stack>
  );
};
