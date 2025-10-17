import { Box, Button, CircularProgress, Stack, Step, StepLabel, Stepper, TextField, Typography } from '@mui/material';
import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useGetSettingsEndpointApiV1SettingsGet, type ProjectCreateRequest, type ProjectRegion } from '../../generated/api';
import { useProjectState } from '../../hooks/useProjectState';
import { useToast } from '../../hooks/useToast';
import { formatErrorMessage } from '../../utils/errorMessages';
import { mapValidationDetailsToFields, parseHttpError } from '../../utils/httpErrors';
import { validateProjectName } from '../../utils/projectValidation';
import { filterSchema, mergeFormData, pickFormData } from '../../utils/settings/SettingsSchemaUtils';
import { fieldsRegistry } from '../settings/registry';
import SettingsForm from '../settings/SettingsForm';

interface NewProjectWizardProps {
  onProjectCreated?: (projectName: string) => void;
  onComplete?: () => void; // used for successful completion to close modal directly
}

export default function NewProjectWizard({ onProjectCreated, onComplete }: NewProjectWizardProps) {
  const navigate = useNavigate();
  const { data: settingsResponse, isLoading } = useGetSettingsEndpointApiV1SettingsGet();
  const baseSchema = useMemo(() => settingsResponse?.jsonSchema as Record<string, unknown> | null, [settingsResponse]);

  // Normalize schema to avoid duplicate union renderings (match Settings.tsx behavior)
  const normalizedBaseSchema = useMemo<Record<string, unknown> | null>(() => {
    if (!baseSchema) return baseSchema;
    try {
      const copy = JSON.parse(JSON.stringify(baseSchema)) as Record<string, unknown>;

      // Region: remove oneOf/anyOf/allOf/discriminator to prevent default union UI
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      const region = (copy as any)?.properties?.region || (copy as any)?.$defs?.UserConfig?.properties?.region;
      if (region && typeof region === 'object') {
        delete region.oneOf;
        delete region.anyOf;
        delete region.allOf;
        delete region.discriminator;
        region.type = 'object';
        region.properties = region.properties || {};
        region.additionalProperties = true;
      }

      // Population: flatten union by removing oneOf etc. (our UI supplies the field)
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      const population = (copy as any)?.properties?.population || (copy as any)?.$defs?.UserConfig?.properties?.population;
      if (population && typeof population === 'object') {
        delete population.oneOf;
        delete population.anyOf;
        delete population.allOf;
        delete population.discriminator;
        population.type = 'object';
        population.properties = population.properties || {};
        population.additionalProperties = true;
      }

      // OSM: flatten union so our custom OsmField controls the UI
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      const osm = (copy as any)?.properties?.osm || (copy as any)?.$defs?.UserConfig?.properties?.osm;
      if (osm && typeof osm === 'object') {
        delete osm.oneOf;
        delete osm.anyOf;
        delete osm.allOf;
        delete osm.discriminator;
        osm.type = 'object';
        osm.properties = osm.properties || {};
        osm.additionalProperties = true;
      }

      return copy;
    } catch {
      return baseSchema;
    }
  }, [baseSchema]);

  // Steps: 0 - Name, 1 - Region, 2 - OSM, 3 - Population, 4 - Review
  const steps = ['Project name', 'Study region', 'OSM data', 'Population data', 'Review'];
  const [activeStep, setActiveStep] = useState(0);
  const [name, setName] = useState('');
  const [settingsDraft, setSettingsDraft] = useState<Record<string, unknown>>({});
  const [creating, setCreating] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<{ name?: string; region?: string; osm?: string; population?: string } | null>(null);
  const nameError = validateProjectName(name);
  const isNameValid = !nameError && name.trim().length > 0;
  const { showError, showSuccess } = useToast();

  // Unified project lifecycle
  const { createAndOpen } = useProjectState();

  // Compute schemas for steps 1 and 2
  const regionSchema = useMemo(() => (normalizedBaseSchema ? filterSchema(normalizedBaseSchema, ['region']) : null), [normalizedBaseSchema]);
  const osmSchema = useMemo(() => (normalizedBaseSchema ? filterSchema(normalizedBaseSchema, ['osm']) : null), [normalizedBaseSchema]);
  const populationSchema = useMemo(() => (normalizedBaseSchema ? filterSchema(normalizedBaseSchema, ['population']) : null), [normalizedBaseSchema]);
  // otherKeys/otherSchema removed; we use targeted steps instead

  // Seed defaults from backend config so review step isn't empty if user doesn't interact
  useEffect(() => {
    const cfg = settingsResponse?.config as Record<string, unknown> | undefined;
    if (!cfg) return;
    setSettingsDraft(prev => {
      if (prev && Object.keys(prev).length > 0) return prev;
      type RegionCfg = { type: 'place' | 'file' | 'bounds' } & Record<string, unknown>;
      type OsmCfg = { type: 'overpass' | 'file' } & Record<string, unknown>;
      type PopulationCfg = { type: 'ghspop' | 'file' } & Record<string, unknown>;
      const initial = pickFormData(cfg, ['region', 'osm', 'population']) as {
        region?: RegionCfg;
        osm?: OsmCfg;
        population?: PopulationCfg;
      };

      initial.region = { type: 'place' } as RegionCfg;
      initial.osm = { type: 'overpass' } as OsmCfg;
      initial.population = { type: 'ghspop' } as PopulationCfg;

      return initial as Record<string, unknown>;
    });
  }, [settingsResponse]);


  const handleNext = async () => {
    // After name step, just move to next step - don't create project yet
    if (activeStep === 0) {
      // Just move to next step, project will be created in handleCreate
    }
    setActiveStep(s => Math.min(s + 1, steps.length - 1));
  };
  const handleBack = () => setActiveStep(s => Math.max(s - 1, 0));

  const handleRegionChange = (payload: { formData: Record<string, unknown> }) => {
    setSettingsDraft(prev => mergeFormData(prev, pickFormData(payload.formData, ['region'])));
  };
  // no-op placeholder for removed step

  const canNext = useMemo(() => {
    if (activeStep === 0) return isNameValid;
    return true;
  }, [activeStep, isNameValid]);

  const handleCreate = async () => {
    // Prepare the settings from wizard steps
    const wizardSettings = {
      region: settingsDraft.region,
      osm: settingsDraft.osm,
      population: settingsDraft.population
    };

    setCreating(true);
    try {
      console.log('[NewProjectWizard] Creating project with settings:', {
        projectName: name,
        settings: wizardSettings
      });

      // Build typed payload
      const defaultRegion: ProjectRegion = { name: name, bounds: [7.58, 45.0, 7.75, 45.12], crs: 'EPSG:4326' };
      const payload: ProjectCreateRequest = {
        name,
        description: '',
        region: defaultRegion,
        indicators: [],
        createDirectories: true,
        writeConfigTemplate: true,
        initialSettings: wizardSettings as ProjectCreateRequest['initialSettings'],
      };

      // Single-source creation and selection
      setFieldErrors(null);
      await createAndOpen(name, payload as ProjectCreateRequest);

      // Inform parent about the created project
      try { onProjectCreated?.(name); } catch { /* no-op */ void 0; }

      showSuccess('Project created and activated successfully');

      // Navigate to home page without full reload
      console.log('[NewProjectWizard] Navigating to home page');
      navigate('/');

      // Close modal without confirmation on success
      console.log('[NewProjectWizard] calling onComplete');
      onComplete?.();
    } catch (e: unknown) {
      const parsed = parseHttpError(e);
      if (parsed.status === 422) {
        setFieldErrors(mapValidationDetailsToFields(parsed.details));
      }
      const specific = parsed.detail ? ` ${parsed.detail}` : '';
      const errorMsg = `Failed to create project: ${formatErrorMessage(e)}${specific ? ` ${specific}` : ''}`;

      console.error('[NewProjectWizard] Project creation failed:', {
        error: e,
        message: errorMsg,
        projectName: name,
        settings: wizardSettings
      });

      showError(errorMsg);
      // Don't call onClose here - let user retry or manually cancel
    } finally {
      setCreating(false);
    }
  };

  // removed quick create flow

  if (isLoading || !baseSchema) {
    return (
      <Box sx={{ py: 6, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        <CircularProgress />
      </Box>
    );
  }

  return (
    <Stack spacing={3} sx={{ minWidth: { xs: 300, sm: 500 } }}>
      <Stepper activeStep={activeStep} alternativeLabel>
        {steps.map(label => (
          <Step key={label}>
            <StepLabel>{label}</StepLabel>
          </Step>
        ))}
      </Stepper>

      {activeStep === 0 && (
        <Stack spacing={2}>
          <TextField
            autoFocus
            label="Project name"
            value={name}
            onChange={(e) => setName(e.target.value)}
            helperText={fieldErrors?.name || nameError || 'Use lowercase letters, numbers, and hyphens only'}
            error={Boolean(fieldErrors?.name) || (Boolean(nameError) && name.length > 0)}
            slotProps={{ formHelperText: { sx: { color: 'text.secondary' } } }}
            placeholder="e.g., my-project"
          />
        </Stack>
      )}

      {activeStep === 1 && regionSchema && (
        <>
        <SettingsForm
          schema={regionSchema}
          formData={settingsDraft}
          onChange={handleRegionChange}
          uiSchema={{ region: { 'ui:field': 'RegionSelector', 'ui:options': { title: false } } } as Record<string, unknown>}
          fields={fieldsRegistry as unknown as Record<string, unknown>}
          formContext={{ activeProject: '' }}
        />
        {fieldErrors?.region && (
          <Typography variant="caption" color="error" sx={{ mt: 1 }}>{fieldErrors.region}</Typography>
        )}
        </>
      )}

      {activeStep === 2 && osmSchema && (
        <>
        <SettingsForm
          schema={osmSchema}
          formData={settingsDraft}
          onChange={(payload) => setSettingsDraft(prev => mergeFormData(prev, pickFormData(payload.formData, ['osm'])))}
          uiSchema={{ osm: { 'ui:field': 'OsmField', 'ui:options': { title: false } } } as Record<string, unknown>}
          fields={fieldsRegistry as unknown as Record<string, unknown>}
          formContext={{ activeProject: '' }}
        />
        {fieldErrors?.osm && (
          <Typography variant="caption" color="error" sx={{ mt: 1 }}>{fieldErrors.osm}</Typography>
        )}
        </>
      )}

      {activeStep === 3 && populationSchema && (
        <>
        <SettingsForm
          schema={populationSchema}
          formData={settingsDraft}
          onChange={(payload) => setSettingsDraft(prev => mergeFormData(prev, pickFormData(payload.formData, ['population'])))}
          fields={fieldsRegistry as unknown as Record<string, unknown>}
          uiSchema={{ population: { 'ui:field': 'PopulationField', 'ui:options': { title: false } } } as Record<string, unknown>}
          formContext={{ activeProject: '' }}
        />
        {fieldErrors?.population && (
          <Typography variant="caption" color="error" sx={{ mt: 1 }}>{fieldErrors.population}</Typography>
        )}
        </>
      )}

      {activeStep === 4 && (
        <Stack spacing={2}>
          <Typography variant="subtitle1">Review</Typography>
          <Box sx={{ fontFamily: 'monospace', fontSize: 12, p: 2, bgcolor: 'action.hover', borderRadius: 1 }}>
            {JSON.stringify({ name, settings: settingsDraft }, null, 2)}
          </Box>
        </Stack>
      )}

      <Stack direction="row" spacing={2} justifyContent="space-between" alignItems="center">
        <Button onClick={handleBack} disabled={activeStep === 0 || creating}>Back</Button>
        <Stack direction="row" spacing={2}>
          {activeStep < steps.length - 1 ? (
            <Button variant="contained" onClick={handleNext} disabled={!canNext || creating}>Next</Button>
          ) : (
            <Button variant="contained" onClick={handleCreate} disabled={creating}>
              {creating ? 'Creating…' : 'Create project'}
            </Button>
          )}
        </Stack>
      </Stack>
    </Stack>
  );
}
