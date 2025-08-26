import { useState, useEffect } from 'react';
import {
  Dialog,
  DialogTitle,
  DialogContent,
  DialogActions,
  Button,
  Box,
  Typography,
  Alert,
  Divider,
  Chip,
  Grid,
} from '@mui/material';
import { PlayArrow } from '@mui/icons-material';
import SchemaBasedForm from './SchemaBasedForm';
import type { IndicatorSchema } from '../../services/api';
import { useCommonToasts } from '../../hooks/useCommonToasts';

interface Layer {
  name?: string;
  type?: string;
}

export interface RunIndicatorDialogProps {
  open: boolean;
  indicator: IndicatorSchema | null;
  onClose: () => void;
  onRun: (parameters: Record<string, unknown>) => void;
  loading?: boolean;
}

export default function RunIndicatorDialog({
  open,
  indicator,
  onClose,
  onRun,
  loading = false,
}: RunIndicatorDialogProps) {
  const toasts = useCommonToasts();
  const [parameters, setParameters] = useState<Record<string, unknown>>({});
  const [validationErrors, setValidationErrors] = useState<string[]>([]);

  // Handle case where indicator has no parameters (which is valid)
  const hasParameters = indicator && indicator.properties && typeof indicator.properties === 'object';
  const hasOutputs = indicator && indicator.layers && Array.isArray(indicator.layers) && indicator.layers.length > 0;

  // Separate geographical and technical parameters
  const geographicalParams = ['place', 'bounds', 'geometry', 'crs'];
  const technicalParams = Object.keys(indicator?.properties || {}).filter(key => !geographicalParams.includes(key));
  
  const hasGeographicalParams = geographicalParams.some(param => 
    indicator?.properties && param in indicator.properties
  );
  const hasTechnicalParams = technicalParams.length > 0;

  // Reset parameters when dialog opens with new indicator
  useEffect(() => {
    // Logger.debug('RunIndicatorDialog useEffect', { open, indicator });
    if (open && indicator && hasParameters && indicator.properties) {
      const defaults: Record<string, unknown> = {};
      try {
        Object.entries(indicator.properties).forEach(([key, field]) => {
          if (field && typeof field === 'object' && 'default' in field && field.default !== undefined) {
            defaults[key] = field.default;
          }
        });
        setParameters(defaults);
        setValidationErrors([]);
      } catch (error) {
        toasts.showError('Error setting default parameters. Please try again.');
        setParameters({});
        setValidationErrors([]);
      }
    } else {
      setParameters({});
      setValidationErrors([]);
    }
  }, [open, indicator, hasParameters]);

  const handleParametersChange = (newParameters: Record<string, unknown>) => {
    setParameters(newParameters);
    setValidationErrors([]);
  };

  const validateParameters = (): boolean => {
    if (!hasParameters || !indicator.properties) return true; // No parameters to validate

    const errors: string[] = [];
    
    try {
      // Check required parameters
      Object.entries(indicator.properties).forEach(([key, field]) => {
        if (field && typeof field === 'object' && 'required' in field && field.required && 
            (parameters[key] === undefined || parameters[key] === null || parameters[key] === '')) {
          errors.push(`Parameter '${key}' is required`);
        }
      });
    } catch (error) {
      toasts.showError('Error validating parameters. Please check your input.');
      errors.push('Error validating parameters');
    }

    setValidationErrors(errors);
    return errors.length === 0;
  };

  const getRequiredParametersCount = () => {
    if (!hasParameters || !indicator.properties) return 0;
    
    try {
      return Object.values(indicator.properties).filter(param => 
        param && typeof param === 'object' && 'required' in param && param.required
      ).length;
    } catch (error) {
      toasts.showError('Error counting required parameters.');
      return 0;
    }
  };

  const getOptionalParametersCount = () => {
    if (!hasParameters || !indicator.properties) return 0;
    
    try {
      return Object.values(indicator.properties).filter(param => 
        param && typeof param === 'object' && 'required' in param && !param.required
      ).length;
    } catch (error) {
      toasts.showError('Error counting optional parameters.');
      return 0;
    }
  };

  const handleRun = () => {
    if (validateParameters()) {
      onRun(parameters);
    }
  };

  // Early return if no indicator
  if (!indicator) {
    return null;
  }

  return (
    <Dialog open={open} onClose={onClose} maxWidth="md" fullWidth>
      <DialogTitle>
        <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
          <PlayArrow color="primary" />
          Run Indicator: {indicator.title || 'Unknown Indicator'}
        </Box>
      </DialogTitle>

      <DialogContent>
        <Box sx={{ mb: 3 }}>
          {indicator.description && (
            <Typography variant="body1" color="text.secondary" sx={{ mb: 2 }}>
              {indicator.description}
            </Typography>
          )}

          <Grid container spacing={2} sx={{ mb: 2 }}>
            <Grid size="auto">
              <Chip
                label={`${getRequiredParametersCount()} Required`}
                color="primary"
                variant="outlined"
                size="small"
              />
            </Grid>
            <Grid size="auto">
              <Chip
                label={`${getOptionalParametersCount()} Optional`}
                color="default"
                variant="outlined"
                size="small"
              />
            </Grid>
          </Grid>

          <Divider sx={{ my: 2 }} />

          {/* Outputs Preview */}
          <Box sx={{ mb: 3 }}>
            <Typography variant="h6" gutterBottom>
              Outputs
            </Typography>
            <Grid container spacing={1}>
              {hasOutputs && indicator.layers ? (
                indicator.layers.map((layer: unknown, index: number) => {
                  const layerData = layer as Layer;
                  return (
                    <Grid size="auto" key={index}>
                      <Chip
                        label={`${layerData.name || `Layer ${index + 1}`}: ${layerData.type || 'unknown'}`}
                        size="small"
                        variant="outlined"
                      />
                    </Grid>
                  );
                })
              ) : (
                <Typography variant="body2" color="text.secondary" sx={{ fontStyle: 'italic' }}>
                  No outputs defined for this indicator.
                </Typography>
              )}
            </Grid>
          </Box>

          {/* Validation Errors */}
          {validationErrors.length > 0 && (
            <Alert severity="error" sx={{ mb: 2 }}>
              <Typography variant="body2" component="div">
                Please fix the following errors:
              </Typography>
              <ul style={{ margin: '8px 0', paddingLeft: '20px' }}>
                {validationErrors.map((error, index) => (
                  <li key={index}>
                    <Typography variant="body2">{error}</Typography>
                  </li>
                ))}
              </ul>
            </Alert>
          )}

          {/* Dynamic Form for Parameters */}
          {hasParameters && indicator.properties ? (
            <Box>
              {/* Geographical Parameters Section */}
              {hasGeographicalParams && (
                <Box sx={{ mb: 3 }}>
                  <Typography variant="h6" gutterBottom sx={{ color: 'primary.main' }}>
                    Geographic Extent
                  </Typography>
                  <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
                    Define the geographic area for analysis. You can provide a place name, coordinates, or a custom geometry.
                  </Typography>
                  <SchemaBasedForm
                    schema={Object.fromEntries(
                      Object.entries(indicator.properties).filter(([key]) => geographicalParams.includes(key))
                    )}
                    initialValues={parameters}
                    onChange={handleParametersChange}
                    disabled={loading}
                  />
                </Box>
              )}

              {/* Technical Parameters Section */}
              {hasTechnicalParams && (
                <Box>
                  <Typography variant="h6" gutterBottom sx={{ color: 'secondary.main' }}>
                    Technical Parameters
                  </Typography>
                  <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
                    Configure indicator-specific computation parameters.
                  </Typography>
                  <SchemaBasedForm
                    schema={Object.fromEntries(
                      Object.entries(indicator.properties).filter(([key]) => technicalParams.includes(key))
                    )}
                    initialValues={parameters}
                    onChange={handleParametersChange}
                    disabled={loading}
                  />
                </Box>
              )}
            </Box>
          ) : (
            <Typography variant="body2" color="text.secondary" sx={{ fontStyle: 'italic', textAlign: 'center', py: 2 }}>
              No parameters required for this indicator.
            </Typography>
          )}
        </Box>
      </DialogContent>

      <DialogActions>
        <Button onClick={onClose} disabled={loading}>
          Cancel
        </Button>
        <Button
          onClick={handleRun}
          variant="contained"
          disabled={loading || validationErrors.length > 0}
          startIcon={<PlayArrow />}
        >
          {loading ? 'Running...' : 'Run Indicator'}
        </Button>
      </DialogActions>
    </Dialog>
  );
}
