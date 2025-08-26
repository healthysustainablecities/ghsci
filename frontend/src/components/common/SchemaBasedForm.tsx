import { useState, useEffect } from 'react';
import {
  TextField,
  Select,
  MenuItem,
  FormControl,
  InputLabel,
  FormHelperText,
  Switch,
  FormControlLabel,
  Box,
  Typography,
  Grid,
} from '@mui/material';
import type { SchemaField } from '../../types/api';

interface SchemaBasedFormProps {
  schema: Record<string, SchemaField>;
  initialValues: Record<string, unknown>;
  onChange: (values: Record<string, unknown>) => void;
  disabled?: boolean;
}

export default function SchemaBasedForm({
  schema,
  initialValues,
  onChange,
  disabled = false,
}: SchemaBasedFormProps) {
  const [values, setValues] = useState<Record<string, unknown>>(initialValues);
  const [errors, setErrors] = useState<Record<string, string>>({});

  useEffect(() => {
    setValues(initialValues);
  }, [initialValues]);

  const handleFieldChange = (fieldName: string, value: unknown) => {
    const newValues = { ...values, [fieldName]: value };
    setValues(newValues);
    
    // Validate the field
    const fieldError = validateField(value, schema[fieldName]);
    setErrors(prev => ({
      ...prev,
      [fieldName]: fieldError
    }));

    // Call onChange with the new values
    onChange(newValues);
  };

  const validateField = (value: unknown, field: SchemaField): string => {
    if (field.required && (value === undefined || value === null || value === '')) {
      return 'This field is required';
    }

    if (value === undefined || value === null || value === '') {
      return ''; // Empty optional field is valid
    }

    switch (field.type) {
      case 'string':
        if (typeof value !== 'string') return 'Must be a string';
        if (field.minLength && value.length < field.minLength) {
          return `Minimum length is ${field.minLength} characters`;
        }
        if (field.maxLength && value.length > field.maxLength) {
          return `Maximum length is ${field.maxLength} characters`;
        }
        if (field.pattern) {
          const regex = new RegExp(field.pattern);
          if (!regex.test(value)) {
            return 'Invalid format';
          }
        }
        break;
      
      case 'number':
        if (typeof value !== 'number') return 'Must be a number';
        if (field.minimum !== undefined && value < field.minimum) {
          return `Minimum value is ${field.minimum}`;
        }
        if (field.maximum !== undefined && value > field.maximum) {
          return `Maximum value is ${field.maximum}`;
        }
        break;
      
      case 'boolean':
        if (typeof value !== 'boolean') return 'Must be true or false';
        break;

      case 'array':
        if (!Array.isArray(value)) return 'Must be an array';
        if (field.minItems && value.length < field.minItems) {
          return `Minimum ${field.minItems} items required`;
        }
        if (field.maxItems && value.length > field.maxItems) {
          return `Maximum ${field.maxItems} items allowed`;
        }
        break;

      case 'object':
        if (typeof value !== 'object' || value === null) return 'Must be an object';
        break;
    }

    return '';
  };

  const renderField = (fieldName: string, field: SchemaField) => {
    const value = values[fieldName];
    const error = errors[fieldName];
    const isRequired = field.required || false;

    switch (field.type) {
      case 'string':
        if (field.enum && Array.isArray(field.enum)) {
          return (
            <FormControl fullWidth error={!!error} required={isRequired}>
              <InputLabel>{fieldName}</InputLabel>
              <Select
                value={value || ''}
                onChange={(e) => handleFieldChange(fieldName, e.target.value)}
                disabled={disabled}
                label={fieldName}
              >
                {field.enum?.map((option: unknown, index: number) => (
                  <MenuItem key={`${index}-${String(option)}`} value={String(option)}>
                    {String(option)}
                  </MenuItem>
                )) || []}
              </Select>
              {error && <FormHelperText>{error}</FormHelperText>}
            </FormControl>
          );
        }
        
        return (
          <TextField
            fullWidth
            label={fieldName}
            value={value || ''}
            onChange={(e) => handleFieldChange(fieldName, e.target.value)}
            error={!!error}
            helperText={error || field.description}
            required={isRequired}
            disabled={disabled}
            multiline={Boolean(field.description && field.description.length > 100)}
            rows={field.description && field.description.length > 100 ? 3 : 1}
          />
        );

      case 'number':
        return (
          <TextField
            fullWidth
            label={fieldName}
            type="number"
            value={value || ''}
            onChange={(e) => handleFieldChange(fieldName, Number(e.target.value))}
            error={!!error}
            helperText={error || field.description}
            required={isRequired}
            disabled={disabled}
            slotProps={{ htmlInput: { min: field.minimum, max: field.maximum, step: 'any' } }}
          />
        );

      case 'boolean':
        return (
          <FormControlLabel
            control={
              <Switch
                checked={Boolean(value)}
                onChange={(e) => handleFieldChange(fieldName, e.target.checked)}
                disabled={disabled}
              />
            }
            label={fieldName}
          />
        );

      case 'array':
        if (field.items && field.items.type === 'number' && fieldName.toLowerCase().includes('bounds')) {
          // Special handling for bounds array [minx, miny, maxx, maxy] as four numeric inputs
          const bounds = Array.isArray(value) && value.length === 4 ? (value as number[]) : [
            undefined,
            undefined,
            undefined,
            undefined,
          ];
          const updateBound = (index: number, newVal: string) => {
            const parsed = newVal === '' ? undefined : Number(newVal);
            const next = [...bounds];
            next[index] = Number.isFinite(parsed as number) ? (parsed as number) : (undefined as unknown as number);
            // Only commit when all four values are numbers
            if (next.every((n) => typeof n === 'number')) {
              handleFieldChange(fieldName, next as number[]);
            } else {
              // Allow partial editing without committing invalid array
              setValues((prev) => ({ ...prev, [fieldName]: next }));
            }
          };
          return (
            <Box>
              <Typography variant="caption" color="text.secondary" sx={{ mb: 1, display: 'block' }}>
                {field.description || 'Enter bounds as [minX, minY, maxX, maxY]'}
              </Typography>
              <Grid container spacing={1}>
                <Grid size={{ xs: 6, sm: 3 }}>
                  <TextField
                    fullWidth
                    label="minX"
                    type="number"
                    value={bounds[0] ?? ''}
                    onChange={(e) => updateBound(0, e.target.value)}
                    disabled={disabled}
                  />
                </Grid>
                <Grid size={{ xs: 6, sm: 3 }}>
                  <TextField
                    fullWidth
                    label="minY"
                    type="number"
                    value={bounds[1] ?? ''}
                    onChange={(e) => updateBound(1, e.target.value)}
                    disabled={disabled}
                  />
                </Grid>
                <Grid size={{ xs: 6, sm: 3 }}>
                  <TextField
                    fullWidth
                    label="maxX"
                    type="number"
                    value={bounds[2] ?? ''}
                    onChange={(e) => updateBound(2, e.target.value)}
                    disabled={disabled}
                  />
                </Grid>
                <Grid size={{ xs: 6, sm: 3 }}>
                  <TextField
                    fullWidth
                    label="maxY"
                    type="number"
                    value={bounds[3] ?? ''}
                    onChange={(e) => updateBound(3, e.target.value)}
                    disabled={disabled}
                  />
                </Grid>
              </Grid>
              {error && (
                <Typography variant="caption" color="error">{error}</Typography>
              )}
            </Box>
          );
        }
        return (
          <TextField
            fullWidth
            label={fieldName}
            value={Array.isArray(value) ? value.join(', ') : ''}
            onChange={(e) => {
              const arrayValue = e.target.value
                .split(',')
                .map(item => item.trim())
                .filter(item => item.length > 0);
              handleFieldChange(fieldName, arrayValue);
            }}
            error={!!error}
            helperText={error || field.description || 'Enter values separated by commas'}
            placeholder="Enter values separated by commas"
            disabled={disabled}
          />
        );

      case 'object':
        return (
          <TextField
            fullWidth
            label={fieldName}
            value={typeof value === 'object' ? JSON.stringify(value, null, 2) : ''}
            onChange={(e) => {
              try {
                const objValue = e.target.value ? JSON.parse(e.target.value) : {};
                handleFieldChange(fieldName, objValue);
              } catch {
                // Invalid JSON, don't update
              }
            }}
            error={!!error}
            helperText={error || field.description || 'Enter valid JSON object'}
            placeholder='{"type": "Polygon", "coordinates": [[[...]]]}'
            multiline
            rows={4}
            disabled={disabled}
          />
        );

      default:
        return (
          <TextField
            fullWidth
            label={fieldName}
            value={value || ''}
            onChange={(e) => handleFieldChange(fieldName, e.target.value)}
            error={!!error}
            helperText={error || field.description || `Unsupported type: ${field.type}`}
            disabled={disabled}
          />
        );
    }
  };

  const renderFieldWithDescription = (fieldName: string, field: SchemaField) => (
    <Box>
      {field.description && (
        <Typography variant="caption" color="text.secondary" sx={{ mb: 1, display: 'block' }}>
          {field.description}
        </Typography>
      )}
      {renderField(fieldName, field)}
    </Box>
  );

  return (
    <Box>
      <Typography variant="h6" gutterBottom>
        Parameters
      </Typography>
      <Grid container spacing={2}>
        {Object.entries(schema).map(([fieldName, field]) => (
          <Grid size={{ xs: 12, sm: 6 }} key={fieldName}>
            {renderFieldWithDescription(fieldName, field)}
          </Grid>
        ))}
      </Grid>
    </Box>
  );
}
