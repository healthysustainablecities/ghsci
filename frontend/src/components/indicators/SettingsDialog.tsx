import React, { useState, useMemo } from 'react';
import {
  Dialog,
  DialogTitle,
  DialogContent,
  Paper,
  Box,
  Typography,
  CircularProgress,
  IconButton,
  Stack
} from '@mui/material';
import { Close as CloseIcon } from '@mui/icons-material';
import Form from '@rjsf/mui';
import validator from '@rjsf/validator-ajv8';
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
  onSave
}: SettingsDialogProps) {
  const [loading, setLoading] = useState(false);

  // Transform the ParameterSchema objects into RJSF-compatible schema
  const schema = useMemo(() => {
    if (!indicator?.parameters) {
      return {
        type: 'object',
        title: '',
        properties: {}
      };
    }

    const properties: Record<string, any> = {};
    const required: string[] = [];
    
    Object.entries(indicator.parameters).forEach(([key, param]) => {
      const paramSchema = param as ParameterSchema;
      properties[key] = {
        type: paramSchema.type || 'string',
        title: paramSchema.title || key,
        description: paramSchema.description,
        default: paramSchema.default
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
      required
    };
  }, [indicator]);

  const handleSubmit = async (data: any) => {
    setLoading(true);
    try {
      await onSave(data.formData || {});
      onClose();
    } catch (error) {
      console.error('Failed to save parameters:', error);
    } finally {
      setLoading(false);
    }
  };

  if (!indicator) return null;

  return (
    <Dialog 
      open={open} 
      onClose={onClose}
      maxWidth="md"
      fullWidth
    >
      <DialogTitle>
        <Stack direction="row" justifyContent="space-between" alignItems="center">
          <Box>
            <Typography variant="h6" component="div">
              Settings
            </Typography>
            <Typography variant="body2" color="text.secondary">
              {indicator.description}
            </Typography>
          </Box>
          <IconButton
            onClick={onClose}
            size="small"
            
          >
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
            backgroundColor: 'background.default'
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
                "ui:submitButtonOptions": {
                  submitText: "Save"
                }
              }}
            />
          )}
        </Paper>
      </DialogContent>
    </Dialog>
  );
}
