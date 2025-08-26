import RasterMap from './RasterMap';
import type { JobResponse } from '../../generated/api';

// Example 1: Continuous legend with custom settings
const continuousLegendExample = {
  mode: 'continuous' as const,
  continuous: {
    colormap: 'viridis' as const,
    min: 0,
    max: 100,
    orientation: 'vertical' as const,
    dense: false,
    units: 'm',
    title: 'Elevation'
  },
  elevation: 2,
  border: true,
  radius: 1
};

// Example 2: Categorical legend
const categoricalLegendExample = {
  mode: 'categorical' as const,
  categorical: {
    title: 'Land Cover',
    items: [
      { label: 'Water', color: '#0066cc' },
      { label: 'Forest', color: '#228b22' },
      { label: 'Urban', color: '#8b4513' },
      { label: 'Agriculture', color: '#ffd700' }
    ],
    dense: true,
    orientation: 'horizontal' as const,
    columns: 2,
    swatchSize: 16,
    swatchShape: 'square' as const
  },
  elevation: 1,
  border: true,
  radius: 0.5
};

// Example 3: Compact horizontal continuous legend
const compactHorizontalLegend = {
  mode: 'continuous' as const,
  continuous: {
    orientation: 'horizontal' as const,
    dense: true,
    units: 'dB'
  }
};

// Usage examples:
export function RasterMapWithContinuousLegend({ job, height }: { job: JobResponse; height: number }) {
  return (
    <RasterMap 
      job={job} 
      height={height} 
      legend={continuousLegendExample}
    />
  );
}

export function RasterMapWithCategoricalLegend({ job, height }: { job: JobResponse; height: number }) {
  return (
    <RasterMap 
      job={job} 
      height={height} 
      legend={categoricalLegendExample}
    />
  );
}

export function RasterMapWithCompactLegend({ job, height }: { job: JobResponse; height: number }) {
  return (
    <RasterMap 
      job={job} 
      height={height} 
      legend={compactHorizontalLegend}
    />
  );
}

// Example 4: No legend (default behavior)
export function RasterMapWithoutLegend({ job, height }: { job: JobResponse; height: number }) {
  return (
    <RasterMap 
      job={job} 
      height={height}
      // legend prop omitted - no legend will be shown
    />
  );
}