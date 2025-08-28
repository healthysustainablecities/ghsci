import { useState, useCallback, useMemo, useEffect } from 'react';
import { 
  Box, 
  Typography, 
  Alert, 
  AlertTitle,
  CircularProgress,  
  Paper,  
  Snackbar,
  Container,
  Stack,
  Button
} from '@mui/material';
import { Save as SaveIcon } from '@mui/icons-material';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import Form from '@rjsf/mui';
import validator from '@rjsf/validator-ajv8';
import { useGetSettingsEndpointApiV1SettingsGet } from '../generated/api';
import { useCommonToasts } from '../hooks/useCommonToasts';

// Define a more specific type for form data
type FormData = Record<string, unknown>;

const Settings = () => {
  const queryClient = useQueryClient();
  const toasts = useCommonToasts();
  const [formData, setFormData] = useState<FormData | null>(null);
  const [isDirty, setIsDirty] = useState(false);

  const { data: schemaResponse, isLoading: schemaLoading, error: schemaError } = useGetSettingsEndpointApiV1SettingsGet();
  
  const { data: currentSettings, isLoading: settingsLoading } = useGetSettingsEndpointApiV1SettingsGet();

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
    if (currentSettings?.data?.config && !formData) {
      setFormData(currentSettings.data.config);
    }
  }, [currentSettings, formData]);

  const handleFormChange = useCallback((data: { formData?: FormData }) => {
    if (data.formData) {
      setFormData(data.formData);
    }
  }, []);

  const handleSave = useCallback(() => {
    if (formData) {
      saveSettingsMutation.mutate(formData);
    }
  }, [formData, saveSettingsMutation]);

  // Memoize schema to avoid unnecessary re-renders
  const schema = useMemo(() => 
    schemaResponse?.data?.jsonSchema, 
    [schemaResponse]
  );

  // Loading state
  if (schemaLoading || settingsLoading) {
    return (
      <Container maxWidth="lg">
        <Box sx={{ 
          display: 'flex', 
          justifyContent: 'center', 
          alignItems: 'center', 
          minHeight: '400px' 
        }}>
          <Stack spacing={2} alignItems="center">
            <CircularProgress size={40} />
            <Typography variant="body2" color="text.secondary">
              Loading settings...
            </Typography>
          </Stack>
        </Box>
      </Container>
    );
  }

  // Error states
  if (schemaError) {
    return (
      <Container maxWidth="lg">
        <Box sx={{ py: 3 }}>
          <Typography variant="h4" component="h1" gutterBottom>
            Application Settings
          </Typography>
          <Alert severity="error">
            <AlertTitle>Schema Error</AlertTitle>
            Failed to load settings schema: {schemaError.message}
          </Alert>
        </Box>
      </Container>
    );
  }

  if (!schemaResponse || !currentSettings) {
    return (
      <Container maxWidth="lg">
        <Box sx={{ py: 3 }}>
          <Typography variant="h4" component="h1" gutterBottom>
            Application Settings
          </Typography>
          <Alert severity="warning">
            <AlertTitle>No Data</AlertTitle>
            No schema or settings data found.
          </Alert>
        </Box>
      </Container>
    );
  }

  if (!schema) {
    return (
      <Container maxWidth="lg">
        <Box sx={{ py: 3 }}>
          <Typography variant="h4" component="h1" gutterBottom>
            Application Settings
          </Typography>
          <Alert severity="error">
            <AlertTitle>Invalid Schema</AlertTitle>
            Invalid schema format.
          </Alert>
        </Box>
      </Container>
    );
  }

  return (
    <Container maxWidth="lg">
           
          <Box>
            <Form
              schema={schema}
              formData={formData}
              validator={validator}
              onChange={handleFormChange}
              showErrorList={false}
              noHtml5Validate
              omitExtraData
              onSubmit={() => {
                return handleSave();
              }}
              uiSchema={{
                "ui:submitButtonOptions": {
                  submitText: "Save"
                }
              }}
            />
          </Box>

    </Container>
  );
};

export default Settings;
