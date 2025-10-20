/**
 * StyleBuilder utility for generating data-driven styling.
 *
 * This utility handles:
 * - Generating color palettes
 * - Creating data breaks (quantiles, equal-interval)
 * - Building Deck.GL styling objects
 * - Color scheme management
 */

import type { StatsResponse } from '../generated/api';

export type ColorScheme = 'viridis' | 'plasma' | 'inferno' | 'magma' | 'blues' | 'reds' | 'greens' | 'oranges' | 'purples';

export type BreakMethod = 'quantiles' | 'equal-interval' | 'natural-breaks';

export interface StyleConfig {
  attribute: string;
  colorScheme: ColorScheme;
  breakMethod: BreakMethod;
  numClasses: number;
  opacity?: number;
  strokeWidth?: number;
  strokeColor?: string;
}

export interface ColorStop {
  value: number;
  color: [number, number, number, number]; // RGBA
}

export interface StyleResult {
  getFillColor: (feature: any) => [number, number, number, number];
  getLineColor?: (feature: any) => [number, number, number, number];
  getLineWidth?: (feature: any) => number;
  breaks: number[];
  colors: [number, number, number, number][];
  colorStops: ColorStop[];
}

/**
 * Predefined color schemes for data visualization.
 */
const COLOR_SCHEMES: Record<ColorScheme, [number, number, number, number][]> = {
  viridis: [
    [68, 1, 84, 255],
    [59, 82, 139, 255],
    [33, 144, 140, 255],
    [92, 200, 99, 255],
    [253, 231, 37, 255],
  ],
  plasma: [
    [13, 8, 135, 255],
    [75, 3, 161, 255],
    [125, 3, 168, 255],
    [168, 34, 150, 255],
    [203, 75, 119, 255],
    [229, 125, 93, 255],
    [248, 181, 70, 255],
    [253, 231, 37, 255],
  ],
  inferno: [
    [0, 0, 4, 255],
    [31, 9, 72, 255],
    [85, 15, 109, 255],
    [136, 23, 108, 255],
    [186, 54, 85, 255],
    [220, 93, 75, 255],
    [244, 140, 70, 255],
    [252, 196, 79, 255],
    [252, 255, 164, 255],
  ],
  magma: [
    [0, 0, 4, 255],
    [28, 16, 68, 255],
    [79, 18, 123, 255],
    [129, 37, 129, 255],
    [181, 54, 122, 255],
    [229, 80, 103, 255],
    [251, 135, 97, 255],
    [254, 194, 135, 255],
    [255, 255, 255, 255],
  ],
  blues: [
    [8, 48, 107, 255],
    [8, 81, 156, 255],
    [33, 113, 181, 255],
    [66, 146, 198, 255],
    [107, 174, 214, 255],
    [158, 202, 225, 255],
    [198, 219, 239, 255],
    [222, 235, 247, 255],
    [247, 251, 255, 255],
  ],
  reds: [
    [103, 0, 13, 255],
    [165, 15, 21, 255],
    [203, 24, 29, 255],
    [239, 59, 44, 255],
    [251, 106, 74, 255],
    [252, 146, 114, 255],
    [252, 187, 161, 255],
    [254, 224, 210, 255],
    [255, 245, 240, 255],
  ],
  greens: [
    [0, 68, 27, 255],
    [0, 109, 44, 255],
    [35, 139, 69, 255],
    [65, 171, 93, 255],
    [116, 196, 118, 255],
    [161, 217, 155, 255],
    [199, 233, 192, 255],
    [229, 245, 224, 255],
    [247, 252, 245, 255],
  ],
  oranges: [
    [127, 39, 4, 255],
    [166, 54, 3, 255],
    [204, 76, 2, 255],
    [236, 112, 20, 255],
    [254, 153, 41, 255],
    [254, 196, 79, 255],
    [254, 217, 118, 255],
    [254, 237, 177, 255],
    [255, 247, 220, 255],
  ],
  purples: [
    [45, 0, 75, 255],
    [67, 0, 117, 255],
    [84, 39, 136, 255],
    [106, 81, 163, 255],
    [128, 125, 186, 255],
    [158, 154, 200, 255],
    [188, 189, 220, 255],
    [218, 218, 235, 255],
    [242, 242, 247, 255],
  ],
};

/**
 * StyleBuilder class for generating data-driven styling.
 */
export class StyleBuilder {
  private config: StyleConfig;

  constructor(config: StyleConfig) {
    this.config = {
      opacity: 255,
      strokeWidth: 1,
      strokeColor: '#000000',
      ...config,
    };
  }

  /**
   * Build styling functions and data for Deck.GL layers.
   */
  buildStyle(analysis: StatsResponse): StyleResult {
    if (!this.isAnalysisSuitable(analysis)) {
      throw new Error('Analysis data is not suitable for styling');
    }

    const breaks = this.generateBreaks(analysis);
    const colors = this.generateColors(breaks.length);
    const colorStops = this.createColorStops(breaks, colors);

    return {
      getFillColor: this.createFillColorFunction(breaks, colors),
      getLineColor: this.createLineColorFunction(breaks, colors),
      getLineWidth: this.createLineWidthFunction(),
      breaks,
      colors,
      colorStops,
    };
  }

  /**
   * Check if analysis data is suitable for styling.
   */
  private isAnalysisSuitable(analysis: StatsResponse): boolean {
    return (
      analysis.is_numeric &&
      analysis.count >= 10 &&
      analysis.min !== analysis.max &&
      !isNaN(analysis.min) &&
      !isNaN(analysis.max)
    );
  }

  /**
   * Generate data breaks based on the configured method.
   */
  private generateBreaks(analysis: StatsResponse): number[] {
    const { min, max } = analysis;
    const { breakMethod, numClasses } = this.config;

    switch (breakMethod) {
      case 'quantiles':
        return this.generateQuantileBreaks(min, max, numClasses);
      case 'equal-interval':
        return this.generateEqualIntervalBreaks(min, max, numClasses);
      case 'natural-breaks':
        return this.generateNaturalBreaks(analysis, numClasses);
      default:
        return this.generateQuantileBreaks(min, max, numClasses);
    }
  }

  /**
   * Generate quantile-based breaks.
   */
  private generateQuantileBreaks(min: number, max: number, numClasses: number): number[] {
    const breaks = [min];
    for (let i = 1; i < numClasses; i++) {
      const quantile = i / numClasses;
      breaks.push(min + (max - min) * quantile);
    }
    breaks.push(max);
    return breaks;
  }

  /**
   * Generate equal-interval breaks.
   */
  private generateEqualIntervalBreaks(min: number, max: number, numClasses: number): number[] {
    const interval = (max - min) / numClasses;
    const breaks = [min];
    for (let i = 1; i < numClasses; i++) {
      breaks.push(min + interval * i);
    }
    breaks.push(max);
    return breaks;
  }

  /**
   * Generate natural breaks (simplified version).
   * In a real implementation, this would use Jenks optimization.
   */
  private generateNaturalBreaks(analysis: StatsResponse, numClasses: number): number[] {
    // For now, use quantiles as a fallback
    // TODO: Implement proper Jenks natural breaks algorithm
    return this.generateQuantileBreaks(analysis.min, analysis.max, numClasses);
  }

  /**
   * Generate colors based on the configured color scheme.
   */
  private generateColors(numColors: number): [number, number, number, number][] {
    const baseColors = COLOR_SCHEMES[this.config.colorScheme];

    if (numColors <= baseColors.length) {
      return baseColors.slice(0, numColors);
    }

    // Interpolate colors if we need more than available
    return this.interpolateColors(baseColors, numColors);
  }

  /**
   * Interpolate colors to create more color stops.
   */
  private interpolateColors(
    baseColors: [number, number, number, number][],
    numColors: number
  ): [number, number, number, number][] {
    const colors: [number, number, number, number][] = [];

    for (let i = 0; i < numColors; i++) {
      const ratio = i / (numColors - 1);
      const colorIndex = ratio * (baseColors.length - 1);
      const lowerIndex = Math.floor(colorIndex);
      const upperIndex = Math.ceil(colorIndex);
      const localRatio = colorIndex - lowerIndex;

      if (lowerIndex === upperIndex) {
        colors.push(baseColors[lowerIndex]);
      } else {
        const lowerColor = baseColors[lowerIndex];
        const upperColor = baseColors[upperIndex];

        const r = Math.round(lowerColor[0] + (upperColor[0] - lowerColor[0]) * localRatio);
        const g = Math.round(lowerColor[1] + (upperColor[1] - lowerColor[1]) * localRatio);
        const b = Math.round(lowerColor[2] + (upperColor[2] - lowerColor[2]) * localRatio);
        const a = Math.round(lowerColor[3] + (upperColor[3] - lowerColor[3]) * localRatio);

        colors.push([r, g, b, a]);
      }
    }

    return colors;
  }

  /**
   * Create color stops for the legend.
   */
  private createColorStops(
    breaks: number[],
    colors: [number, number, number, number][]
  ): ColorStop[] {
    return breaks.map((value, index) => ({
      value,
      color: colors[index],
    }));
  }

  /**
   * Create fill color function for Deck.GL.
   */
  private createFillColorFunction(
    breaks: number[],
    colors: [number, number, number, number][]
  ): (feature: any) => [number, number, number, number] {
    return (feature: any): [number, number, number, number] => {
      const value = feature.properties[this.config.attribute];
      if (value === null || value === undefined || isNaN(value)) {
        return [200, 200, 200, 128] as [number, number, number, number]; // Gray for missing values
      }

      // Find the appropriate color for this value
      for (let i = 0; i < breaks.length - 1; i++) {
        if (value >= breaks[i] && value < breaks[i + 1]) {
          return colors[i];
        }
      }

      // Handle the last break (inclusive)
      if (value >= breaks[breaks.length - 1]) {
        return colors[colors.length - 1];
      }

      return colors[0]; // Fallback
    };
  }

  /**
   * Create line color function for Deck.GL.
   * For data-driven styling, use the same color as fill but with full opacity.
   */
  private createLineColorFunction(breaks: number[], colors: [number, number, number, number][]): (feature: any) => [number, number, number, number] {
    // For data-driven styling, we want the line color to match the fill color
    // but with full opacity for better visibility
    return (feature: any): [number, number, number, number] => {
      const fillColor = this.createFillColorFunction(breaks, colors)(feature);
      return [fillColor[0], fillColor[1], fillColor[2], 255]; // Full opacity for lines
    };
  }

  /**
   * Create line width function for Deck.GL.
   */
  private createLineWidthFunction(): (feature: any) => number {
    return (_feature: any): number => this.config.strokeWidth!;
  }

  /**
   * Convert hex color to RGBA array.
   */
  private hexToRgba(hex: string): [number, number, number, number] {
    const r = parseInt(hex.slice(1, 3), 16);
    const g = parseInt(hex.slice(3, 5), 16);
    const b = parseInt(hex.slice(5, 7), 16);
    return [r, g, b, this.config.opacity!];
  }

  /**
   * Update configuration.
   */
  updateConfig(newConfig: Partial<StyleConfig>): void {
    this.config = { ...this.config, ...newConfig };
  }

  /**
   * Get current configuration.
   */
  getConfig(): StyleConfig {
    return { ...this.config };
  }
}

/**
 * Utility function to create a default StyleBuilder.
 */
export function createDefaultStyleBuilder(attribute: string): StyleBuilder {
  return new StyleBuilder({
    attribute,
    colorScheme: 'viridis',
    breakMethod: 'quantiles',
    numClasses: 5,
    opacity: 200,
    strokeWidth: 1,
    strokeColor: '#000000',
  });
}

/**
 * Utility function to check if analysis is suitable for styling.
 */
export function isAnalysisSuitableForStyling(analysis: StatsResponse): boolean {
  return (
    analysis.is_numeric &&
    analysis.count >= 10 &&
    analysis.min !== analysis.max &&
    !isNaN(analysis.min) &&
    !isNaN(analysis.max)
  );
}
