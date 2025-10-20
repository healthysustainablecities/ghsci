import { Code as CodeIcon, Refresh as RefreshIcon, Save as SaveIcon, ViewList as ViewListIcon } from '@mui/icons-material';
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
    ToggleButton,
    ToggleButtonGroup,
    Typography,
} from '@mui/material';
import Form from '@rjsf/mui';
import validator from '@rjsf/validator-ajv8';
import { useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import FileUploadWidget from '../components/settings/FileUploadWidget';
import OsmField from '../components/settings/OsmField';
import { PoisField } from '../components/settings/PoisField';
import PopulationField from '../components/settings/PopulationField';
import RegionSelector from '../components/settings/RegionSelector';
import YamlEditor from '../components/settings/YamlEditor';
import { useGetSettingsEndpointApiV1SettingsGet, useGetSettingsRawApiV1SettingsRawGet, useUpdateSettingsApiV1SettingsPut, useUpdateSettingsRawApiV1SettingsRawPut } from '../generated/api';
import { useCommonToasts } from '../hooks/useCommonToasts';
import { getOsmUiSchema, getPoisUiSchema, getPopulationUiSchema, getRegionUiSchema } from '../utils/forms/uiSchemas';
import { getYamlSyntaxError, isValidYaml, stringifyYaml, validateYamlConfig } from '../utils/yamlUtils';

// Define a more specific type for form data
type FormData = Record<string, unknown>;

// Define proper types for configuration data
interface ConfigData {
  _core_paths?: string[];
  [key: string]: unknown;
}

// Type for stripped configuration (without meta fields)
type CleanConfigData = Omit<ConfigData, '_core_paths'>;

// Types for form data sections
interface RegionData {
  [key: string]: unknown;
}

interface OsmData {
  [key: string]: unknown;
}

interface PoisData {
  [key: string]: unknown;
}

interface PopulationData {
  [key: string]: unknown;
}

const Settings = () => {
  const queryClient = useQueryClient();
  const toasts = useCommonToasts();
  const [formData, setFormData] = useState<FormData | null>(null);
  const [originalData, setOriginalData] = useState<FormData | null>(null);
  const [isDirty, setIsDirty] = useState(false);

  // YAML editor state
  const [editorMode, setEditorMode] = useState<'form' | 'yaml'>('form');
  const [yamlContent, setYamlContent] = useState<string>('');
  const [yamlError, setYamlError] = useState<string | null>(null);
  const baseYamlRef = useRef<string>('');

  const userInteractedRef = useRef<boolean>(false);
  const isProcessingChangeRef = useRef<boolean>(false);

  // Single API call for both schema and current settings
  const {
    data: settingsResponse,
    isLoading: settingsLoading,
    error: settingsError,
  } = useGetSettingsEndpointApiV1SettingsGet({
    query: {
      // Force refetch on mount to get fresh data from server
      refetchOnMount: true,
      // Reduce stale time for settings to ensure fresh data
      staleTime: 0,
      // Always refetch when window regains focus for settings
      refetchOnWindowFocus: true,
      // Force refetch every time the component mounts
      refetchOnReconnect: true,
      // Disable caching completely for settings
      gcTime: 0,
    },
  });

  // Settings update mutation using generated hook
  const saveSettingsMutation = useUpdateSettingsApiV1SettingsPut({
    mutation: {
      onSuccess: () => {
        toasts.showSuccess('Settings saved successfully!');
        setIsDirty(false);
        queryClient.invalidateQueries({ queryKey: ['/api/v1/settings'] });
      },
      onError: (error: Error) => {
        toasts.showError(`Failed to save settings: ${error.message}`);
      },
    },
  });

  // Initialize form data when settings load
  useEffect(() => {
    if (settingsResponse?.config) {
      const { config } = settingsResponse;

      // Strip meta fields to avoid false positives
      const strip = (v: ConfigData | null): CleanConfigData | null => {
        if (!v) return null;
        const { _core_paths, ...rest } = v;
        return rest;
      };
      const cleanConfig = strip(config);
      setFormData(cleanConfig);
      setOriginalData(cleanConfig);
      setIsDirty(false);
      userInteractedRef.current = false; // Reset interaction flag
    }
  }, [settingsResponse]);

  // Load raw YAML when entering YAML mode, always refetch from backend to reflect file on disk
  const rawYamlQuery = useGetSettingsRawApiV1SettingsRawGet({});
  useEffect(() => {
    if (editorMode !== 'yaml') return;
    // Force a refetch from backend, then load into editor
    rawYamlQuery.refetch?.().then((res: { data?: { content?: string } }) => {
      const payload = res?.data ?? rawYamlQuery.data;
      const raw = (payload as { content?: string } | undefined)?.content;
      if (typeof raw === 'string' && raw.length > 0) {
        setYamlContent(raw);
        baseYamlRef.current = raw;
      } else if (formData) {
        const yamlString = stringifyYaml(formData);
        setYamlContent(yamlString);
        baseYamlRef.current = yamlString;
      }
    }).catch(() => {
      // Fallback to current formData if refetch fails
      if (formData) {
        const yamlString = stringifyYaml(formData);
        setYamlContent(yamlString);
        baseYamlRef.current = yamlString;
      }
    });
  }, [editorMode, formData, rawYamlQuery.data]);

  const formDataRef = useRef<FormData | null>(null);
  const originalDataRef = useRef<FormData | null>(null);

  // Update refs when values change
  useEffect(() => {
    formDataRef.current = formData;
  }, [formData]);

  useEffect(() => {
    originalDataRef.current = originalData;
  }, [originalData]);

  const handleFormChange = useCallback(
    (data: { formData?: FormData }) => {
      if (!data.formData || isProcessingChangeRef.current) return;

      // Prevent recursive calls
      isProcessingChangeRef.current = true;

      try {
        // Strip meta fields to avoid false positives
        const strip = (v: FormData | null): CleanConfigData | null => {
          if (!v) return null;
          const { _core_paths, ...rest } = v as ConfigData;
          return rest;
        };

        const cleanData = strip(data.formData);

        // Only update if the data has actually changed to prevent infinite loops
        const currentDataString = JSON.stringify(formDataRef.current);
        const newDataString = JSON.stringify(cleanData);

        if (currentDataString !== newDataString) {
          setFormData(cleanData);
        }

        // Only track changes if user has interacted
        if (userInteractedRef.current) {
          const hasChanges = newDataString !== JSON.stringify(originalDataRef.current);
          setIsDirty(hasChanges);
        }
      } finally {
        // Reset the processing flag
        isProcessingChangeRef.current = false;
      }
    },
    [] // No dependencies to prevent recreation
  );

  const handleReset = useCallback(() => {
    if (originalData) {
      setFormData(originalData);
      if (editorMode === 'yaml') {
        const yamlString = stringifyYaml(originalData);
        setYamlContent(yamlString);
      }
      setYamlError(null);
      setIsDirty(false);
      userInteractedRef.current = false;
    }
  }, [originalData, editorMode]);

  // Track latest formData to avoid stale state when saving via custom button
  const latestFormDataRef = useRef<FormData | null>(null);

  // Memoize schema to avoid unnecessary re-renders
  const schema = useMemo(
    () => settingsResponse?.jsonSchema,
    [settingsResponse]
  );

  const handleFormSubmit = useCallback((submitted: FormData) => {
    const cleanFormData: Record<string, unknown> = { ...submitted };
    delete cleanFormData['_core_paths'];
    saveSettingsMutation.mutate({ data: cleanFormData });
  }, [saveSettingsMutation]);

  // Memoized onChange handler for the Form component
  const handleFormOnChange = useCallback((data: { formData?: FormData }) => {
    if (editorMode !== 'form') return;
    handleFormChange(data);
    if (data.formData) {
      latestFormDataRef.current = data.formData as FormData;
    }
  }, [editorMode, handleFormChange]);

  const rawSaveMutation = useUpdateSettingsRawApiV1SettingsRawPut({
    mutation: {
      onSuccess: () => {
        toasts.showSuccess('Settings saved successfully!');
        setIsDirty(false);
        // Invalidate both structured and raw settings queries
        queryClient.invalidateQueries({ queryKey: ['/api/v1/settings'] });
        queryClient.invalidateQueries({ queryKey: ['/api/v1/settings/raw'] });
      },
      onError: (error: Error) => {
        toasts.showError(`Failed to save YAML: ${error.message}`);
      },
    },
  });
  const handleSaveClick = useCallback(() => {
    if (editorMode === 'yaml') {
      // Validate YAML content before saving
      if (!schema) {
        toasts.showError('Schema not available for validation');
        return;
      }

      // Quick syntax guard
      if (!isValidYaml(yamlContent)) {
        setYamlError('Invalid YAML syntax');
        toasts.showError('Invalid YAML syntax');
        return;
      }
      const validation = validateYamlConfig(yamlContent, schema);
      if (!validation.valid) {
        setYamlError(validation.errors?.join('\n') || 'Validation failed');
        toasts.showError('YAML validation failed. Please fix the errors and try again.');
        return;
      }

      // Save raw YAML to preserve comments
      rawSaveMutation.mutate({ data: { content: yamlContent } });
      setYamlError(null);
    } else {
      // Form mode - use existing logic
      const submitted = (latestFormDataRef.current ?? formData) as FormData | null;
      if (submitted) {
        handleFormSubmit(submitted);
      }
    }
  }, [editorMode, yamlContent, schema, formData, handleFormSubmit, toasts, rawSaveMutation]);

  // Stable region data via ref to avoid RJSF re-render issues
  const regionDataRef = useRef<RegionData | null>(null);
  const [regionVersion, setRegionVersion] = useState<number>(0);
  useEffect(() => {
    const prev = regionDataRef.current;
    const next = (formData as { region?: RegionData })?.region;
    regionDataRef.current = next;
    // Bump version when region value changes (shallow compare JSON)
    const prevKey = prev ? JSON.stringify(prev) : '';
    const nextKey = next ? JSON.stringify(next) : '';
    if (prevKey !== nextKey) {
      setRegionVersion((v) => v + 1);
    }
  }, [formData]);

  // Stable OSM data via ref to avoid RJSF re-render issues
  const osmDataRef = useRef<OsmData | null>(null);
  const [osmVersion, setOsmVersion] = useState<number>(0);
  useEffect(() => {
    const prev = osmDataRef.current;
    const next = (formData as { osm?: OsmData })?.osm;
    osmDataRef.current = next;
    // Bump version when OSM value changes (shallow compare JSON)
    const prevKey = prev ? JSON.stringify(prev) : '';
    const nextKey = next ? JSON.stringify(next) : '';
    if (prevKey !== nextKey) {
      setOsmVersion((v) => v + 1);
    }
  }, [formData]);

  // Stable POIS data via ref to avoid RJSF re-render issues
  const poisDataRef = useRef<PoisData | null>(null);
  const [poisVersion, setPoisVersion] = useState<number>(0);
  useEffect(() => {
    const prev = poisDataRef.current;
    const next = (formData as { pois?: PoisData })?.pois;
    poisDataRef.current = next;
    // Bump version when POIS value changes (shallow compare JSON)
    const prevKey = prev ? JSON.stringify(prev) : '';
    const nextKey = next ? JSON.stringify(next) : '';
    if (prevKey !== nextKey) {
      setPoisVersion((v) => v + 1);
    }
  }, [formData]);

  // Stable Population data via ref to avoid RJSF re-render issues
  const populationDataRef = useRef<PopulationData | null>(null);
  const [populationVersion, setPopulationVersion] = useState<number>(0);
  useEffect(() => {
    const prev = populationDataRef.current;
    const next = (formData as { population?: PopulationData })?.population;
    populationDataRef.current = next;
    // Bump version when Population value changes (shallow compare JSON)
    const prevKey = prev ? JSON.stringify(prev) : '';
    const nextKey = next ? JSON.stringify(next) : '';
    if (prevKey !== nextKey) {
      setPopulationVersion((v) => v + 1);
    }
  }, [formData]);

  // Strip oneOf/anyOf/allOf from region and population to avoid default union UI duplicating our custom fields
  const normalizedSchema = useMemo(() => {
    if (!schema) return schema;
    try {
      const copy = JSON.parse(JSON.stringify(schema));

      // Handle region section - check both possible locations
      const region = copy?.properties?.region || copy?.$defs?.UserConfig?.properties?.region;
      if (region) {
        delete region.oneOf;
        delete region.anyOf;
        delete region.allOf;
        delete region.discriminator;

        // Replace with a generic object schema to prevent RJSF from filtering it out
        region.type = 'object';
        region.properties = {};
        region.additionalProperties = true;
      }

      // Handle OSM section - check both possible locations
      const osm = copy?.properties?.osm || copy?.$defs?.UserConfig?.properties?.osm;
      if (osm) {
        delete osm.oneOf;
        delete osm.anyOf;
        delete osm.allOf;
        delete osm.discriminator;

        // Replace with a generic object schema to prevent RJSF from filtering it out
        osm.type = 'object';
        osm.properties = {};
        osm.additionalProperties = true;
      }

      // Handle population section (flattened union at top-level)
      if (copy?.properties?.population) {
        const pop = copy.properties.population;
        delete pop.oneOf;
        delete pop.anyOf;
        delete pop.allOf;
        delete pop.discriminator;
        pop.type = 'object';
        // Don't clear properties - let the custom field handle the structure
        pop.additionalProperties = true;
      }

      // Handle POIS section - check both possible locations
      const pois = copy?.properties?.pois || copy?.$defs?.UserConfig?.properties?.pois;
      if (pois) {
        delete pois.oneOf;
        delete pois.anyOf;
        delete pois.allOf;
        delete pois.discriminator;

        // Replace with a generic object schema to prevent RJSF from filtering it out
        pois.type = 'object';
        pois.properties = {};
        pois.additionalProperties = true;
      }

      return copy;
    } catch {
      return schema;
    }
  }, [schema]);

  // Derive project name for file browsing: prefer meta.activeProject, fallback to parsing configFilePath
  const effectiveProject = useMemo(() => {
    const meta = settingsResponse?.meta as { activeProject?: string; configFilePath?: string } | undefined;
    if (meta?.activeProject) return meta.activeProject;
    const p = meta?.configFilePath;
    if (p) {
      const marker = '/projects/';
      const idx = p.indexOf(marker);
      if (idx !== -1) {
        const rest = p.substring(idx + marker.length);
        const seg = rest.split('/')[0];
        if (seg) return seg;
      }
    }
    return undefined;
  }, [settingsResponse]);

  const uiSchema = useMemo(() => ({
    ...getRegionUiSchema(),
    ...getOsmUiSchema(),
    ...getPopulationUiSchema(),
    ...getPoisUiSchema(),
  }), []);

  // Memoized formContext value computed unconditionally to keep hook order stable
  const formContextValue = useMemo(() => ({
    activeProject: effectiveProject,
    setUserInteracted: () => { userInteractedRef.current = true; },
    getRegionData: () => regionDataRef.current,
    regionVersion,
    getOsmData: () => osmDataRef.current,
    osmVersion,
    getPoisData: () => poisDataRef.current,
    poisVersion,
    getPopulationData: () => populationDataRef.current,
    populationVersion,
  }), [effectiveProject, regionVersion, osmVersion, poisVersion, populationVersion]);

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
            Failed to load settings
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

  // Note: RJSF's default oneOf selector may still render if the produced schema uses oneOf.
  // We rely on using a custom field for `region` to override default rendering.

  return (
    <Box>
      <Paper sx={{ m: 0, p: 3 }}>
        <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', mb: 2 }}>
          <Typography variant="h5" component="h2">
            Settings
          </Typography>
          <ToggleButtonGroup
            value={editorMode}
            exclusive
            onChange={(_, newMode) => {
              if (newMode !== null && newMode !== editorMode) {
                setEditorMode(newMode);
              }
            }}
            size="small"
            sx={{ ml: 2 }}
          >
            <ToggleButton value="form" aria-label="form editor">
              <ViewListIcon sx={{ mr: 1 }} />
              Form
            </ToggleButton>
            <ToggleButton value="yaml" aria-label="yaml editor">
              <CodeIcon sx={{ mr: 1 }} />
              YAML
            </ToggleButton>
          </ToggleButtonGroup>
        </Box>
        <Divider sx={{ mb: 3 }} />


        {/* Unmount Form while in YAML mode to prevent hidden update loops */}
        {editorMode === 'form' && (
          <Form
            schema={normalizedSchema || schema}
            formData={formData}
            validator={validator}
            onChange={handleFormOnChange}
            showErrorList={false}
            noHtml5Validate
            omitExtraData={false}
            onSubmit={({ formData: submitted }) => handleFormSubmit(submitted as FormData)}
            uiSchema={{
              'ui:submitButtonOptions': {
                norender: true,
              },
              'ui:title': '',
              ...uiSchema,
            }}
            fields={{
              RegionSelector,
              OsmField,
              FileUploadWidget,
              PopulationField,
              PoisField,
            }}
            formContext={formContextValue}
          />
        )}

        {editorMode === 'yaml' && (
          <Box>
          <YamlEditor
            value={yamlContent}
            onChange={(value) => {
              setYamlContent(value);
              if (!value) {
                setYamlError(null);
              } else {
                const err = getYamlSyntaxError(value);
                setYamlError(err ? err.message : null);
              }
              setIsDirty(value !== baseYamlRef.current);
            }}
            height="500px"
          />
          {yamlError && (
            <Alert severity="error" sx={{ mt: 2 }}>
              <AlertTitle>YAML Error</AlertTitle>
              {yamlError}
            </Alert>
          )}
        </Box>
        )}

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
          <Stack direction="row" spacing={2}>
            <Button
              variant="outlined"

              onClick={handleReset}
              disabled={!isDirty || !!yamlError || saveSettingsMutation.isPending || rawSaveMutation.isPending}
              startIcon={<RefreshIcon />}
              size="medium"
            >
              reload
            </Button>

            <Button
              variant="contained"
              onClick={handleSaveClick}
              disabled={!isDirty || !!yamlError || saveSettingsMutation.isPending || rawSaveMutation.isPending}
              startIcon={
                (saveSettingsMutation.isPending || rawSaveMutation.isPending) ? (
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
              {(saveSettingsMutation.isPending || rawSaveMutation.isPending) ? 'Saving...' : 'Save'}
            </Button>
          </Stack>
        </Stack>

        {/* Dirty State Warning */}
        {isDirty && (
          <Alert severity="info" sx={{ mt: 2 }}>
            You have unsaved changes. Click "Save" to apply them.
          </Alert>
        )}
      </Paper>
    </Box>
  );
};

export default Settings;
