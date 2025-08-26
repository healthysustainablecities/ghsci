import { useState, useEffect, useRef } from 'react';
import {
  Box,
  TextField,
  FormControl,
  FormControlLabel,

  Checkbox,
  Select,
  MenuItem,
  InputLabel,
  FormHelperText,
  Typography,
  Switch,
  Slider,
  Stack,
} from '@mui/material';
import type { IndicatorSchema } from '../../types/api';
import { 
  filterNonGeographicParameters, 
  getDefaultParameterValues,
  validateParameterValues 
} from '../../utils/parameterUtils';

interface IndicatorParametersFormProps {
  schema: IndicatorSchema;
  values: Record<string, unknown>;
  onChange: (values: Record<string, unknown>) => void;
  onValidationChange?: (isValid: boolean, errors: Record<string, string>) => void;
}

export default function IndicatorParametersForm({
  schema,
  values,
  onChange,
  onValidationChange,
}: IndicatorParametersFormProps) {
  const [errors, setErrors] = useState<Record<string, string>>({});
  
  // Store stable references for callback functions
  const onChangeRef = useRef(onChange);
  const onValidationChangeRef = useRef(onValidationChange);
  
  // Update refs when props change
  useEffect(() => {
    onChangeRef.current = onChange;
    onValidationChangeRef.current = onValidationChange;
  }, [onChange, onValidationChange]);
  
  const nonGeoParams = filterNonGeographicParameters(schema);
  const paramKeys = Object.keys(nonGeoParams);
  const paramKeysLength = paramKeys.length;
  const valuesKeysLength = Object.keys(values).length;
  
  // Initialize with defaults if values are empty
  useEffect(() => {
    if (paramKeysLength > 0 && valuesKeysLength === 0) {
      const defaults = getDefaultParameterValues(schema);
      onChangeRef.current(defaults);
    }
  }, [schema, paramKeysLength, valuesKeysLength]);
  
  // Validate values whenever they change
  useEffect(() => {
    const validation = validateParameterValues(values, schema);
    setErrors(validation.errors);
    onValidationChangeRef.current?.(validation.isValid, validation.errors);
  }, [values, schema]);
  
  const handleValueChange = (paramName: string, value: unknown) => {
    onChangeRef.current({
      ...values,
      [paramName]: value,
    });
  };
  
  const renderParameterField = (paramName: string, paramSchema: any) => {
    const value = values[paramName];
    const error = errors[paramName];
    const label = paramSchema.title || paramName;
    const description = paramSchema.description;
    const required = schema.required?.includes(paramName) || false;
    
    // Handle different parameter types
    switch (paramSchema.type) {
      case 'string':
        if (paramSchema.enum && Array.isArray(paramSchema.enum)) {
          // Enum select
          return (
            <FormControl key={paramName} fullWidth error={Boolean(error)} size="small">
              <InputLabel required={required}>{label}</InputLabel>
              <Select
                value={value || ''}
                label={label}
                onChange={(e) => handleValueChange(paramName, e.target.value)}
              >
                {paramSchema.enum.map((option: string) => (
                  <MenuItem key={option} value={option}>
                    {option}
                  </MenuItem>
                ))}
              </Select>
              {description && <FormHelperText>{description}</FormHelperText>}
              {error && <FormHelperText error>{error}</FormHelperText>}
            </FormControl>
          );
        } else {
          // Text input
          return (
            <TextField
              key={paramName}
              fullWidth
              size="small"
              label={label}
              value={value || ''}
              onChange={(e) => handleValueChange(paramName, e.target.value)}
              error={Boolean(error)}
              helperText={error || description}
              required={required}
              multiline={paramSchema.format === 'textarea'}
              rows={paramSchema.format === 'textarea' ? 3 : 1}
            />
          );
        }
      
      case 'number':
      case 'integer':
        if (paramSchema.minimum !== undefined && paramSchema.maximum !== undefined) {
          // Slider for bounded numbers
          return (
            <Box key={paramName}>
              <Typography variant="body2" gutterBottom>
                {label} {required && '*'}
              </Typography>
              <Slider
                value={typeof value === 'number' ? value : paramSchema.minimum || 0}
                onChange={(_, newValue) => handleValueChange(paramName, newValue)}
                min={paramSchema.minimum}
                max={paramSchema.maximum}
                step={paramSchema.type === 'integer' ? 1 : 0.1}
                marks
                valueLabelDisplay="auto"
              />
              {description && (
                <Typography variant="caption" color="text.secondary">
                  {description}
                </Typography>
              )}
              {error && (
                <Typography variant="caption" color="error">
                  {error}
                </Typography>
              )}
            </Box>
          );
        } else {
          // Number input
          return (
            <TextField
              key={paramName}
              fullWidth
              size="small"
              type="number"
              label={label}
              value={value || ''}
              onChange={(e) => {
                const numValue = paramSchema.type === 'integer' 
                  ? parseInt(e.target.value) 
                  : parseFloat(e.target.value);
                handleValueChange(paramName, isNaN(numValue) ? '' : numValue);
              }}
              error={Boolean(error)}
              helperText={error || description}
              required={required}
              inputProps={{
                min: paramSchema.minimum,
                max: paramSchema.maximum,
                step: paramSchema.type === 'integer' ? 1 : 'any',
              }}
            />
          );
        }
      
      case 'boolean':
        if (paramSchema.format === 'switch') {
          // Switch
          return (
            <FormControlLabel
              key={paramName}
              control={
                <Switch
                  checked={Boolean(value)}
                  onChange={(e) => handleValueChange(paramName, e.target.checked)}
                />
              }
              label={
                <Box>
                  <Typography variant="body2">
                    {label} {required && '*'}
                  </Typography>
                  {description && (
                    <Typography variant="caption" color="text.secondary">
                      {description}
                    </Typography>
                  )}
                </Box>
              }
            />
          );
        } else {
          // Checkbox
          return (
            <FormControlLabel
              key={paramName}
              control={
                <Checkbox
                  checked={Boolean(value)}
                  onChange={(e) => handleValueChange(paramName, e.target.checked)}
                />
              }
              label={
                <Box>
                  <Typography variant="body2">
                    {label} {required && '*'}
                  </Typography>
                  {description && (
                    <Typography variant="caption" color="text.secondary">
                      {description}
                    </Typography>
                  )}
                </Box>
              }
            />
          );
        }
      
      default:
        // Fallback to text input
        return (
          <TextField
            key={paramName}
            fullWidth
            size="small"
            label={label}
            value={value?.toString() || ''}
            onChange={(e) => handleValueChange(paramName, e.target.value)}
            error={Boolean(error)}
            helperText={error || description}
            required={required}
          />
        );
    }
  };
  
  if (paramKeys.length === 0) {
    return (
      <Typography variant="body2" color="text.secondary" sx={{ p: 2, textAlign: 'center' }}>
        No configurable parameters for this indicator.
      </Typography>
    );
  }
  
  return (
    <Stack spacing={3}>
      {paramKeys.map(paramName => renderParameterField(paramName, nonGeoParams[paramName]))}
    </Stack>
  );
}
