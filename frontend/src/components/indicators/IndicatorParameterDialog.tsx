import { useState, useEffect, useRef, useCallback } from 'react';
import {
  Dialog,
  DialogTitle,
  DialogContent,
  DialogActions,
  Button,
  Typography,
  Box,
  Divider,
  CircularProgress,
  Alert,
} from '@mui/material';
import type { IndicatorSchema } from '../../generated/api';
import { useGetIndicatorSchemaEndpointApiV1IndicatorsIndicatorIdSchemaGet } from '../../generated/api';
import IndicatorParametersForm from '../common/IndicatorParametersForm';
import { getDefaultParameterValues, hasConfigurableParameters } from '../../utils/parameterUtils';

interface IndicatorParameterDialogProps {
  open: boolean;
  onClose: () => void;
  indicator: IndicatorSchema | null;
  initialValues?: Record<string, unknown>;
  onParametersChange: (parameters: Record<string, unknown>) => void;
}

export default function IndicatorParameterDialog({
  open,
  onClose,
  indicator,
  initialValues = {},
  onParametersChange,
}: IndicatorParameterDialogProps) {
  const [parameterValues, setParameterValues] = useState<Record<string, unknown>>(initialValues);
  const [isValid, setIsValid] = useState(true);
  const [validationErrors, setValidationErrors] = useState<Record<string, string>>({});

  const { data: schema, isLoading, error } = useGetIndicatorSchemaEndpointApiV1IndicatorsIndicatorIdSchemaGet(
    indicator?.id || ''
  );

  // Use ref to track the initial values to avoid recreating on each render
  const initialValuesRef = useRef(initialValues);
  
  // Reset values when dialog opens or indicator changes
  useEffect(() => {
    if (open && schema) {
      const currentInitialValues = initialValuesRef.current;
      if (Object.keys(currentInitialValues).length > 0) {
        setParameterValues(currentInitialValues);
      } else {
        const defaults = getDefaultParameterValues(schema);
        setParameterValues(defaults);
      }
    }
  }, [open, schema]);
  
  // Update ref when initialValues prop changes
  useEffect(() => {
    initialValuesRef.current = initialValues;
  }, [initialValues]);

  const handleClose = () => {
    onClose();
  };

  const handleApply = () => {
    if (isValid) {
      onParametersChange(parameterValues);
      handleClose();
    }
  };

  const handleValidationChange = useCallback((valid: boolean, errors: Record<string, string>) => {
    setIsValid(valid);
    setValidationErrors(errors);
  }, []);

  if (!indicator) return null;

  return (
    <Dialog 
      open={open} 
      onClose={handleClose} 
      maxWidth="md" 
      fullWidth
      disableRestoreFocus
      disableEnforceFocus={false}
      aria-labelledby="parameter-dialog-title"
      aria-describedby="parameter-dialog-description"
      TransitionProps={{
        onExited: () => {
          // Clear any lingering focus after dialog fully closes
          if (document.activeElement && document.activeElement instanceof HTMLElement) {
            document.activeElement.blur();
          }
        }
      }}
    >
      <DialogTitle id="parameter-dialog-title">
        Configure Parameters: {indicator.name}
      </DialogTitle>
      
      <DialogContent>
        <Box sx={{ mb: 2 }} id="parameter-dialog-description">
          <Typography variant="body2" color="text.secondary">
            {indicator.description}
          </Typography>
        </Box>
        
        <Divider sx={{ my: 2 }} />
        
        {isLoading && (
          <Box sx={{ display: 'flex', justifyContent: 'center', p: 3 }}>
            <CircularProgress size={24} />
            <Typography variant="body2" sx={{ ml: 2 }}>
              Loading parameter schema...
            </Typography>
          </Box>
        )}
        
        {error && (
          <Alert severity="error" sx={{ mb: 2 }}>
            Failed to load parameter schema: {error.message}
          </Alert>
        )}
        
        {schema && !hasConfigurableParameters(schema) && (
          <Typography variant="body2" color="text.secondary" sx={{ p: 2, textAlign: 'center' }}>
            This indicator has no additional parameters to configure.
            Geographic parameters are handled by the region selector.
          </Typography>
        )}
        
        {schema && hasConfigurableParameters(schema) && (
          <Box>
            <Typography variant="subtitle2" gutterBottom>
              Configuration Parameters
            </Typography>
            <Typography variant="caption" color="text.secondary" gutterBottom sx={{ display: 'block', mb: 2 }}>
              Geographic parameters (region, bounds, etc.) are handled automatically by the region selector.
            </Typography>
            
            <IndicatorParametersForm
              schema={schema}
              values={parameterValues}
              onChange={setParameterValues}
              onValidationChange={handleValidationChange}
            />
            
            {!isValid && Object.keys(validationErrors).length > 0 && (
              <Alert severity="warning" sx={{ mt: 2 }}>
                Please fix the validation errors above before applying.
              </Alert>
            )}
          </Box>
        )}
      </DialogContent>
      
      <DialogActions>
        <Button onClick={handleClose}>Cancel</Button>
        <Button 
          variant="contained" 
          onClick={handleApply}
          disabled={!isValid || isLoading}
        >
          Save
        </Button>
      </DialogActions>
    </Dialog>
  );
}
