/**
 * Modular Results Components - Central Export
 *
 * This file provides a clean API for importing the modular results map components.
 * Use ResultsMapViewer as the main entry point, which orchestrates all other components.
 */

// Main orchestrator component - MODULAR VERSION
export {
  ResultsMapViewer as default,
  ResultsMapViewer,
} from './ResultsMapViewer';

// Layer components for direct use
export { RasterLayer } from './layers/RasterLayer';
export { VectorLayer } from './layers/VectorLayer';

// Layer types and configurations
export type {
  LayerComponentProps,
  LayerConfig,
  LayerController,
  LayerExtensions,
  RasterLayerConfig,
  VectorLayerConfig,
} from './layers';

// Control components
export { ColorMapControl } from './controls/ColorMapControl.tsx';
export { IndicatorSelector } from './controls/IndicatorSelector.tsx';
export { LayerSelector } from './controls/LayerSelector.tsx';
export { OpacityControl } from './controls/OpacityControl.tsx';
export { RegionSelector } from './controls/RegionSelector.tsx';

// Legend component
export { MapLegend } from './MapLegend';
export type { MapLegendLayer, MapLegendProps } from './MapLegend';

// Hooks for data management
export {
  useLayerType,
  useResultsData,
  type SelectedLayer,
  type UseLayerTypeOptions,
  type UseLayerTypeReturn,
  type UseResultsDataOptions,
  type UseResultsDataReturn,
} from './hooks';

// Results viewer component
export { default as ResultsViewer } from './ResultsViewer';
