/**
 * Utility functions for handling indicator parameters
 */
import type { IndicatorSchema } from '../types/api';

/**
 * Geographic parameter names that should be filtered out
 * These are handled by the RegionSelector component
 */
const GEOGRAPHIC_PARAMETER_NAMES = [
  'place',
  'bounds',
  'geometry',
  'crs',
  'bbox',
  'extent',
  'region',
  'area',
  'location',
  'coordinates',
  'lat',
  'lon',
  'latitude',
  'longitude',
  'north',
  'south',
  'east',
  'west',
  'x',
  'y',
  'geom',
  'spatial',
];

/**
 * Check if a parameter name is geographic (should be filtered out)
 */
export function isGeographicParameter(paramName: string): boolean {
  const lowerName = paramName.toLowerCase();
  return GEOGRAPHIC_PARAMETER_NAMES.some(geoParam => 
    lowerName.includes(geoParam) || geoParam.includes(lowerName)
  );
}

/**
 * Filter out geographic parameters from a schema
 */
export function filterNonGeographicParameters(schema: IndicatorSchema): Record<string, any> {
  if (!schema.properties) return {};
  
  const filteredProperties: Record<string, any> = {};
  
  for (const [key, value] of Object.entries(schema.properties)) {
    if (!isGeographicParameter(key)) {
      filteredProperties[key] = value;
    }
  }
  
  return filteredProperties;
}

/**
 * Check if an indicator has non-geographic parameters that can be configured
 */
export function hasConfigurableParameters(schema: IndicatorSchema | undefined): boolean {
  if (!schema?.properties) return false;
  
  const nonGeoParams = filterNonGeographicParameters(schema);
  return Object.keys(nonGeoParams).length > 0;
}

/**
 * Get default values for schema parameters
 */
export function getDefaultParameterValues(schema: IndicatorSchema): Record<string, unknown> {
  const defaults: Record<string, unknown> = {};
  const nonGeoParams = filterNonGeographicParameters(schema);
  
  for (const [key, paramSchema] of Object.entries(nonGeoParams)) {
    if (typeof paramSchema === 'object' && paramSchema !== null) {
      // Try to get default from schema
      if ('default' in paramSchema) {
        defaults[key] = paramSchema.default;
      } else if ('type' in paramSchema) {
        // Provide sensible defaults based on type
        switch (paramSchema.type) {
          case 'string':
            defaults[key] = '';
            break;
          case 'number':
          case 'integer':
            defaults[key] = 0;
            break;
          case 'boolean':
            defaults[key] = false;
            break;
          case 'array':
            defaults[key] = [];
            break;
          default:
            defaults[key] = null;
        }
      }
    }
  }
  
  return defaults;
}

/**
 * Validate parameter values against schema
 */
export function validateParameterValues(
  values: Record<string, unknown>, 
  schema: IndicatorSchema
): { isValid: boolean; errors: Record<string, string> } {
  const errors: Record<string, string> = {};
  const nonGeoParams = filterNonGeographicParameters(schema);
  
  for (const [key, paramSchema] of Object.entries(nonGeoParams)) {
    const value = values[key];
    
    if (typeof paramSchema === 'object' && paramSchema !== null) {
      // Check required fields
      if ('required' in schema && Array.isArray(schema.required) && schema.required.includes(key)) {
        if (value === undefined || value === null || value === '') {
          errors[key] = 'This field is required';
          continue;
        }
      }
      
      // Check type validation
      if ('type' in paramSchema && value !== undefined && value !== null) {
        const expectedType = paramSchema.type;
        const actualType = typeof value;
        
        if (expectedType === 'number' || expectedType === 'integer') {
          if (actualType !== 'number' || (expectedType === 'integer' && !Number.isInteger(value))) {
            errors[key] = `Expected ${expectedType}, got ${actualType}`;
          }
        } else if (expectedType !== actualType) {
          errors[key] = `Expected ${expectedType}, got ${actualType}`;
        }
      }
      
      // Check enum values
      if ('enum' in paramSchema && Array.isArray(paramSchema.enum) && value !== undefined) {
        if (!paramSchema.enum.includes(value)) {
          errors[key] = `Value must be one of: ${paramSchema.enum.join(', ')}`;
        }
      }
      
      // Check numeric ranges
      if ('minimum' in paramSchema && typeof value === 'number' && value < paramSchema.minimum) {
        errors[key] = `Value must be at least ${paramSchema.minimum}`;
      }
      if ('maximum' in paramSchema && typeof value === 'number' && value > paramSchema.maximum) {
        errors[key] = `Value must be at most ${paramSchema.maximum}`;
      }
    }
  }
  
  return {
    isValid: Object.keys(errors).length === 0,
    errors
  };
}
