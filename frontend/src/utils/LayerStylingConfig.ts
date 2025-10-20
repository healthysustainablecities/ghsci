/**
 * Layer styling configuration utilities.
 *
 * This module provides helper functions to create appropriate
 * auto-styling configurations for different types of layers.
 */

import type { VectorLayerConfig } from '../components/results/layers/VectorLayerController';

export interface LayerStylingOptions {
  /** Override the detected attribute */
  attribute?: string;
  /** Override the color scheme */
  colorScheme?: 'viridis' | 'plasma' | 'inferno' | 'magma' | 'blues' | 'reds' | 'greens' | 'oranges' | 'purples';
  /** Override the break method */
  breakMethod?: 'quantiles' | 'equal-interval' | 'natural-breaks';
  /** Override the number of classes */
  numClasses?: number;
  /** Override the opacity */
  opacity?: number;
  /** Override the stroke width */
  strokeWidth?: number;
  /** Override the stroke color */
  strokeColor?: string;
}

/**
 * Create auto-styling configuration for a layer based on its name and type.
 */
export function createAutoStylingConfig(
  layerName: string,
  options: LayerStylingOptions = {}
): VectorLayerConfig['autoStyle'] {
  const name = layerName.toLowerCase();

  // Detect layer type and set defaults
  let attribute: string;
  let colorScheme: 'viridis' | 'plasma' | 'inferno' | 'magma' | 'blues' | 'reds' | 'greens' | 'oranges' | 'purples';
  let breakMethod: 'quantiles' | 'equal-interval' | 'natural-breaks';
  let numClasses: number;
  let opacity: number;
  let strokeWidth: number;
  let strokeColor: string;

  if (name.includes('way length') || name.includes('length') || name.includes('street')) {
    // Street/network layers
    attribute = 'length';
    colorScheme = 'viridis';
    breakMethod = 'quantiles';
    numClasses = 15;
    opacity = 10;
    strokeWidth = 1;
    strokeColor = '#ffffff';
  } else if (name.includes('population') || name.includes('density')) {
    // Population layers
    attribute = 'population';
    colorScheme = 'viridis';
    breakMethod = 'quantiles';
    numClasses = 5;
    opacity = 180;
    strokeWidth = 1;
    strokeColor = '#000000';
  } else if (name.includes('income') || name.includes('wealth')) {
    // Economic layers
    attribute = 'income';
    colorScheme = 'greens';
    breakMethod = 'quantiles';
    numClasses = 4;
    opacity = 200;
    strokeWidth = 1;
    strokeColor = '#000000';
  } else if (name.includes('accessibility') || name.includes('access')) {
    // Accessibility layers
    attribute = 'accessibility';
    colorScheme = 'reds';
    breakMethod = 'equal-interval';
    numClasses = 5;
    opacity = 200;
    strokeWidth = 1;
    strokeColor = '#000000';
  } else {
    // Default configuration
    attribute = 'value';
    colorScheme = 'viridis';
    breakMethod = 'quantiles';
    numClasses = 5;
    opacity = 200;
    strokeWidth = 1;
    strokeColor = '#000000';
  }

  // Apply overrides
  return {
    enabled: true,
    attribute: options.attribute || attribute,
    colorScheme: options.colorScheme || colorScheme,
    breakMethod: options.breakMethod || breakMethod,
    numClasses: options.numClasses || numClasses,
    opacity: options.opacity || opacity,
    strokeWidth: options.strokeWidth || strokeWidth,
    strokeColor: options.strokeColor || strokeColor,
  };
}

/**
 * Create a complete vector layer configuration with auto-styling.
 */
export function createVectorLayerConfig(
  id: string,
  path: string,
  layerName: string,
  options: LayerStylingOptions = {}
): Omit<VectorLayerConfig, 'type'> {
  return {
    id,
    path,
    format: 'geojson',
    visible: true,
    opacity: 1,
    autoStyle: createAutoStylingConfig(layerName, options),
    // Fallback manual styling
    style: {
      fillColor: [74, 144, 226, 180] as [number, number, number, number],
      lineColor: [255, 255, 255, 255] as [number, number, number, number],
      lineWidth: 1,
      filled: true,
      stroked: true,
    },
  };
}

/**
 * Get available color schemes for different data types.
 */
export const COLOR_SCHEMES_BY_TYPE = {
  network: ['plasma', 'inferno', 'magma', 'blues'],
  population: ['viridis', 'plasma', 'blues', 'greens'],
  economic: ['greens', 'oranges', 'reds', 'viridis'],
  accessibility: ['reds', 'oranges', 'purples', 'inferno'],
  environmental: ['greens', 'blues', 'viridis', 'plasma'],
  default: ['viridis', 'plasma', 'inferno', 'magma', 'blues', 'reds', 'greens', 'oranges', 'purples'],
} as const;

/**
 * Get recommended attributes for different layer types.
 */
export const ATTRIBUTES_BY_TYPE = {
  network: ['length', 'width', 'lanes', 'speed_limit'],
  population: ['population', 'density', 'count', 'total'],
  economic: ['income', 'wealth', 'value', 'price'],
  accessibility: ['accessibility', 'distance', 'time', 'score'],
  environmental: ['co2', 'emissions', 'quality', 'index'],
  default: ['value', 'count', 'score', 'index'],
} as const;
