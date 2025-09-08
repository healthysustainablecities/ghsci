import { Close as CloseIcon } from '@mui/icons-material';
import {
  Box,
  CircularProgress,
  Dialog,
  DialogContent,
  DialogTitle,
  IconButton,
  Paper,
  Stack,
  Typography,
} from '@mui/material';
import Form from '@rjsf/mui';
import type { RJSFSchema } from '@rjsf/utils';
import validator from '@rjsf/validator-ajv8';
import { useMemo, useState } from 'react';
import type { IndicatorSchema, ParameterSchema } from '../../generated/api';

interface SettingsDialogProps {
  open: boolean;
  onClose: () => void;
  indicator: IndicatorSchema | null;
  onSave: (parameters: Record<string, unknown>) => void;
}

export default function SettingsDialog({
  open,
  onClose,
  indicator,
  onSave,
}: SettingsDialogProps) {
  const [loading, setLoading] = useState(false);

  // Transform the ParameterSchema objects into RJSF-compatible schema
  const schema = useMemo<RJSFSchema>(() => {
    if (!indicator?.parameters) {
      return {
        type: 'object',
        title: '',
        properties: {},
      } as RJSFSchema;
    }

    const properties: NonNullable<RJSFSchema['properties']> = {};
    const required: string[] = [];

    Object.entries(
      indicator.parameters as Record<string, ParameterSchema>
    ).forEach(([key, paramSchema]) => {
      properties[key] = {
        type: (paramSchema.type ?? 'string') as RJSFSchema['type'],
        title: paramSchema.title ?? key,
        description: paramSchema.description ?? undefined,
        default: (paramSchema.default ?? undefined) as RJSFSchema['default'],
      };

      // Add to required array if the parameter is required
      if (paramSchema.required) {
        required.push(key);
      }
    });

    return {
      type: 'object',
      title: '',
      properties,
      required,
    } as RJSFSchema;
  }, [indicator]);

  const handleSubmit = async (data: { formData?: Record<string, unknown> }) => {
    setLoading(true);
    try {
      await onSave(data.formData || {});
      onClose();
    } catch (error: unknown) {
      console.error('Failed to save parameters:', error);
    } finally {
      setLoading(false);
    }
  };

  if (!indicator) return null;

  return (
    <Dialog open={open} onClose={onClose} maxWidth="md" fullWidth>
      <DialogTitle>
        <Stack
          direction="row"
          justifyContent="space-between"
          alignItems="center"
        >
          <Box>
            <Typography variant="h6" component="div">
              Settings
            </Typography>
            <Typography variant="body2" color="text.secondary">
              {indicator.description}
            </Typography>
          </Box>
          <IconButton onClick={onClose} size="small">
            <CloseIcon fontSize="small" />
          </IconButton>
        </Stack>
      </DialogTitle>

      <DialogContent>
        <Paper
          elevation={0}
          sx={{
            p: 2,
            border: 1,
            borderColor: 'divider',
            backgroundColor: theme => theme.vars.palette.background.default,
          }}
        >
          {loading ? (
            <Box display="flex" justifyContent="center" p={3}>
              <CircularProgress />
            </Box>
          ) : (
            <Form
              schema={schema}
              validator={validator}
              onSubmit={handleSubmit}
              uiSchema={{
                'ui:submitButtonOptions': {
                  submitText: 'Save',
                },
              }}
            />
          )}
        </Paper>
      </DialogContent>
    </Dialog>
  );
}
