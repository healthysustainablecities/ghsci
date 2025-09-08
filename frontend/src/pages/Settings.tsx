import { Refresh as RefreshIcon, Save as SaveIcon } from '@mui/icons-material';
import {
  Alert,
  AlertTitle,
  Box,
  Button,
  CircularProgress,
  Divider,
  Paper,
  Skeleton,
  Stack,
  Typography,
} from '@mui/material';
import Form from '@rjsf/mui';
import validator from '@rjsf/validator-ajv8';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useGetSettingsEndpointApiV1SettingsGet } from '../generated/api';
import { useCommonToasts } from '../hooks/useCommonToasts';

// Define a more specific type for form data
type FormData = Record<string, unknown>;

const Settings = () => {
  const queryClient = useQueryClient();
  const toasts = useCommonToasts();
  const [formData, setFormData] = useState<FormData | null>(null);
  const [originalData, setOriginalData] = useState<FormData | null>(null);
  const [isDirty, setIsDirty] = useState(false);

  // Single API call for both schema and current settings
  const {
    data: settingsResponse,
    isLoading: settingsLoading,
    error: settingsError,
  } = useGetSettingsEndpointApiV1SettingsGet();

  // Settings update mutation
  const saveSettingsMutation = useMutation({
    mutationFn: async (data: FormData) => {
      const response = await fetch('/api/v1/settings', {
        method: 'PUT',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify(data),
      });

      if (!response.ok) {
        const error = await response.json();
        throw new Error(error.detail || 'Failed to save settings');
      }

      return response.json();
    },
    onSuccess: () => {
      toasts.showSuccess('Settings saved successfully!');
      setIsDirty(false);
      queryClient.invalidateQueries({ queryKey: ['/api/v1/settings'] });
    },
    onError: (error: Error) => {
      toasts.showError(`Failed to save settings: ${error.message}`);
    },
  });

  // Initialize form data when settings load
  useEffect(() => {
    if (settingsResponse?.data?.config && !formData) {
      const config = settingsResponse.data.config;
      setFormData(config);
      setOriginalData(config);
      setIsDirty(false);
    }
  }, [settingsResponse, formData]);

  const handleFormChange = useCallback(
    (data: { formData?: FormData }) => {
      if (data.formData) {
        setFormData(data.formData);
        // Check if form is dirty by comparing with original
        const hasChanges =
          JSON.stringify(data.formData) !== JSON.stringify(originalData);
        setIsDirty(hasChanges);
      }
    },
    [originalData]
  );

  const handleReset = useCallback(() => {
    if (originalData) {
      setFormData(originalData);
      setIsDirty(false);
    }
  }, [originalData]);

  const handleSave = useCallback(() => {
    if (formData) {
      saveSettingsMutation.mutate(formData);
    }
  }, [formData, saveSettingsMutation]);

  // Memoize schema to avoid unnecessary re-renders
  const schema = useMemo(
    () => settingsResponse?.data?.jsonSchema,
    [settingsResponse]
  );

  // Loading state
  if (settingsLoading) {
    return (
      <Box>
        <Paper sx={{ m: 0, p: 3 }}>
          <Stack spacing={3}>
            <Skeleton variant="text" height={32} width="40%" />
            <Skeleton variant="rectangular" height={200} />
            <Skeleton variant="rectangular" height={120} />
            <Box
              sx={{ mt: 3, display: 'flex', justifyContent: 'space-between' }}
            >
              <Skeleton variant="rectangular" height={40} width={120} />
              <Skeleton variant="rectangular" height={40} width={140} />
            </Box>
          </Stack>
        </Paper>
      </Box>
    );
  }

  // Error states
  if (settingsError) {
    return (
      <Box>
        <Paper sx={{ m: 0, p: 3 }}>
          <Alert severity="error">
            <AlertTitle>Settings Error</AlertTitle>
            Failed to load settings: {settingsError.message}
          </Alert>
        </Paper>
      </Box>
    );
  }

  if (!settingsResponse) {
    return (
      <Box>
        <Paper sx={{ m: 0, p: 3 }}>
          <Alert severity="warning">
            <AlertTitle>No Data</AlertTitle>
            No settings data found.
          </Alert>
        </Paper>
      </Box>
    );
  }

  if (!schema) {
    return (
      <Box>
        <Paper sx={{ m: 0, p: 3 }}>
          <Alert severity="error">
            <AlertTitle>Invalid Schema</AlertTitle>
            Invalid schema format.
          </Alert>
        </Paper>
      </Box>
    );
  }

  return (
    <Box>
      <Paper sx={{ m: 0, p: 3 }}>
        <Typography variant="h5" component="h2" gutterBottom>
          Settings
        </Typography>
        <Divider sx={{ mb: 3 }} />

        {/* Form */}
        <Form
          schema={schema}
          formData={formData}
          validator={validator}
          onChange={handleFormChange}
          showErrorList={false}
          noHtml5Validate
          omitExtraData
          onSubmit={handleSave}
          uiSchema={{
            'ui:submitButtonOptions': {
              norender: true, // Hide default submit button
            },
          }}
        />

        {/* Custom Action Bar */}
        <Divider sx={{ my: 3 }} />
        <Stack
          direction={{ xs: 'column', sm: 'row' }}
          spacing={{ xs: 1, sm: 2 }}
          justifyContent="space-between"
          alignItems={{ xs: 'stretch', sm: 'center' }}
          sx={{
            '& .MuiButton-root': {
              minHeight: { xs: 44, sm: 36 },
            },
          }}
        >
          <Button
            variant="outlined"
            color="secondary"
            onClick={handleReset}
            disabled={!isDirty || saveSettingsMutation.isPending}
            startIcon={<RefreshIcon />}
            size="medium"
          >
            Reset Changes
          </Button>

          <Button
            variant="contained"
            onClick={handleSave}
            disabled={!isDirty || saveSettingsMutation.isPending}
            startIcon={
              saveSettingsMutation.isPending ? (
                <CircularProgress size={16} color="inherit" />
              ) : (
                <SaveIcon />
              )
            }
            size="medium"
            sx={{
              minWidth: { xs: 'auto', sm: 140 },
            }}
          >
            {saveSettingsMutation.isPending ? 'Saving...' : 'Save Settings'}
          </Button>
        </Stack>

        {/* Dirty State Warning */}
        {isDirty && (
          <Alert severity="info" sx={{ mt: 2 }}>
            You have unsaved changes. Click "Save Settings" to apply them.
          </Alert>
        )}
      </Paper>
    </Box>
  );
};

export default Settings;
