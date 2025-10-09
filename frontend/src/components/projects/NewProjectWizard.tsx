import { Box, Button, CircularProgress, Stack, Step, StepLabel, Stepper, TextField, Typography } from '@mui/material';
import { useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useGetSettingsEndpointApiV1SettingsGet } from '../../generated/api';
import { useNewProject, validateProjectName } from '../../hooks/useNewProject';
import { filterSchema, mergeFormData, pickFormData } from '../../utils/settings/SettingsSchemaUtils';
import SettingsForm from '../settings/SettingsForm';

interface NewProjectWizardProps {
  onClose?: () => void;
}

export default function NewProjectWizard({ onClose }: NewProjectWizardProps) {
  const navigate = useNavigate();
  const { data: settingsResponse, isLoading } = useGetSettingsEndpointApiV1SettingsGet();
  const baseSchema = useMemo(() => settingsResponse?.jsonSchema as any, [settingsResponse]);

  // Steps: 0 - Name, 1 - Region, 2 - Other Settings (excluding indicators & region), 3 - Review
  const steps = ['Project name', 'Study region', 'Data sources & settings', 'Review'];
  const [activeStep, setActiveStep] = useState(0);
  const [name, setName] = useState('');
  const [settingsDraft, setSettingsDraft] = useState<Record<string, unknown>>({});
  const nameError = validateProjectName(name);
  const isNameValid = !nameError && name.trim().length > 0;

  // Compute schemas for steps 1 and 2
  const regionSchema = useMemo(() => (baseSchema ? filterSchema(baseSchema, ['region']) : null), [baseSchema]);
  const otherKeys = useMemo(() => {
    if (!baseSchema?.properties) return [] as string[];
    return Object.keys(baseSchema.properties as Record<string, unknown>).filter(k => k !== 'indicators' && k !== 'region');
  }, [baseSchema]);
  const otherSchema = useMemo(() => (baseSchema ? filterSchema(baseSchema, otherKeys) : null), [baseSchema, otherKeys]);

  const { creating, createAndOpen } = useNewProject();

  const handleNext = () => setActiveStep(s => Math.min(s + 1, steps.length - 1));
  const handleBack = () => setActiveStep(s => Math.max(s - 1, 0));

  const handleRegionChange = (payload: { formData: Record<string, unknown> }) => {
    setSettingsDraft(prev => mergeFormData(prev, pickFormData(payload.formData, ['region'])));
  };
  const handleOtherChange = (payload: { formData: Record<string, unknown> }) => {
    setSettingsDraft(prev => mergeFormData(prev, pickFormData(payload.formData, otherKeys)));
  };

  const canNext = useMemo(() => {
    if (activeStep === 0) return isNameValid;
    return true;
  }, [activeStep, isNameValid]);

  const handleCreate = async () => {
    const maybeError = await createAndOpen(name, settingsDraft);
    if (!maybeError) {
      navigate('/');
      onClose?.();
    }
  };

  const handleQuickCreate = async () => {
    if (!isNameValid) return;
    const maybeError = await createAndOpen(name);
    if (!maybeError) {
      navigate('/');
      onClose?.();
    }
  };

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
            error={Boolean(nameError) && name.length > 0}
            helperText={nameError || 'Use lowercase letters, numbers, and hyphens only'}
            slotProps={{ formHelperText: { sx: { color: 'text.secondary' } } }}
            placeholder="e.g., my-project"
          />
        </Stack>
      )}

      {activeStep === 1 && regionSchema && (
        <SettingsForm
          schema={regionSchema}
          formData={settingsDraft}
          onChange={handleRegionChange}
          fields={{ region: require('../settings/RegionSelector').default as any }}
        />
      )}

      {activeStep === 2 && otherSchema && (
        <SettingsForm
          schema={otherSchema}
          formData={settingsDraft}
          onChange={handleOtherChange}
        />
      )}

      {activeStep === 3 && (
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
          {activeStep === 0 && (
            <Button variant="outlined" onClick={handleQuickCreate} disabled={!canNext || creating}>
              {creating ? 'Creating…' : 'Quick create'}
            </Button>
          )}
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
