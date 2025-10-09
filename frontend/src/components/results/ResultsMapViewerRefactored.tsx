/**
 * Refactored Results Map Viewer - Following React Mapping Best Practices
 *
 * Key improvements:
 * - useReducer for complex state management
 * - Custom hooks for separation of concerns
 * - Proper effect separation
 * - Better error handling
 * - Cleaner component structure
 */
import {
    Alert,
    Backdrop,
    Box,
    CircularProgress,
    Typography,
} from '@mui/material';
import React from 'react';

// Map components
import {
    MapContainer
} from '../../spatial/components/MapContainer';

// Control components
import { LayerSelector } from './controls/LayerSelector';
import { OpacityControl } from './controls/OpacityControl';

// Legend component
import { MapLegend, type MapLegendLayer } from './MapLegend';

// Custom hooks
import { useLayerEffects } from '../../hooks/useLayerEffects';
import { useMapRef } from '../../hooks/useMapRef';
import { useMapState } from '../../hooks/useMapState';
import { useIndicators, useResultsData, type SelectedLayer } from './hooks';

export interface ResultsMapViewerProps {
  baseApiUrl: string;
  region?: string;
  results?: ResultItem[];
  initialSelectedLayer?: SelectedLayer;
  showControls?: boolean;
  showLegend?: boolean;
  legendPosition?: 'top-left' | 'top-right' | 'bottom-left' | 'bottom-right' | 'top-center' | 'bottom-center';
  collapsibleLegend?: boolean;
  showLayerNames?: boolean;
  height?: number | string;
}

export const ResultsMapViewerRefactored: React.FC<ResultsMapViewerProps> = ({
  baseApiUrl,
  region,
  results: providedResults,
  initialSelectedLayer,
  showControls = true,
  showLegend = true,
  legendPosition = 'top-right',
  collapsibleLegend = true,
  showLayerNames = true,
  height = 600,
}) => {
  // State management with useReducer
  const { state, actions } = useMapState(initialSelectedLayer);

  // Map reference management
  const { mapRef, setMapRef, fitMapToBounds } = useMapRef();

  // Data fetching
  const {
    results: fetchedResults,
    isLoading,
    error: dataError,
  } = useResultsData(region);

  const { indicators } = useIndicators();

  const results = providedResults || fetchedResults;

  // Layer effects with proper separation
  useLayerEffects({
    selectedLayer: state.selectedLayer,
    baseApiUrl,
    rasterOpacity: state.rasterOpacity,
    onLayersChange: actions.setLayers,
    onLoadingChange: actions.setLoading,
    onError: actions.setError,
    onBoundsReady: (bounds) => {
      fitMapToBounds(bounds);
    },
  });

  // Handle map ready state
  const handleMapReady = React.useCallback(() => {
    actions.setMapReady(true);
  }, [actions]);

  // Handle layer selection
  const handleLayerSelect = React.useCallback((layer: SelectedLayer | null) => {
    actions.selectLayer(layer);
  }, [actions]);

  // Handle opacity change
  const handleOpacityChange = React.useCallback((opacity: number) => {
    actions.setOpacity(opacity);
  }, [actions]);

  // Error state
  if (dataError) {
    return (
      <Alert severity="error" sx={{ m: 2 }}>
        Failed to load results data: {dataError}
      </Alert>
    );
  }

  // Loading state
  if (isLoading) {
    return (
      <Box display="flex" justifyContent="center" alignItems="center" height={height}>
        <CircularProgress />
      </Box>
    );
  }

  // No results
  if (!results || results.length === 0) {
    return (
      <Alert severity="info" sx={{ m: 2 }}>
        No results available for the selected region.
      </Alert>
    );
  }

  // Prepare legend data
  const legendLayers: MapLegendLayer[] = state.deckLayers.map(layer => ({
    id: layer.id,
    name: layer.id,
    type: layer.constructor.name,
    visible: layer.props.visible !== false,
    opacity: layer.props.opacity ?? 1,
  }));

  return (
    <Box sx={{ position: 'relative', height, width: '100%' }}>
      {/* Map Container */}
      <MapContainer
        ref={setMapRef}
        onMapReady={handleMapReady}
        deckLayers={state.deckLayers}
        height={height}
        style={{
          background: '#f0f0f0',
        }}
      />

      {/* Controls */}
      {showControls && (
        <Box sx={{ position: 'absolute', top: 16, left: 16, zIndex: 1000 }}>
          <LayerSelector
            results={results}
            selectedLayer={state.selectedLayer}
            onLayerSelect={handleLayerSelect}
            disabled={state.isLayerLoading}
          />
        </Box>
      )}

      {/* Opacity Control */}
      {state.selectedLayer && (
        <Box sx={{ position: 'absolute', top: 16, right: 16, zIndex: 1000 }}>
          <OpacityControl
            value={state.rasterOpacity}
            onChange={handleOpacityChange}
            disabled={state.isLayerLoading}
          />
        </Box>
      )}

      {/* Legend */}
      {showLegend && state.deckLayers.length > 0 && (
        <Box
          sx={{
            position: 'absolute',
            [legendPosition.includes('top') ? 'top' : 'bottom']: 16,
            [legendPosition.includes('left') ? 'left' : 'right']: 16,
            zIndex: 1000,
          }}
        >
          <MapLegend
            layers={legendLayers}
            collapsible={collapsibleLegend}
            showLayerNames={showLayerNames}
          />
        </Box>
      )}

      {/* Loading Overlay */}
      {state.isLayerLoading && (
        <Backdrop
          sx={{
            position: 'absolute',
            top: 0,
            left: 0,
            right: 0,
            bottom: 0,
            backgroundColor: 'rgba(255, 255, 255, 0.7)',
            zIndex: 2000,
            display: 'flex',
            flexDirection: 'column',
            alignItems: 'center',
            justifyContent: 'center',
          }}
          open={state.isLayerLoading}
        >
          <CircularProgress size={40} />
          <Typography variant="body2" sx={{ mt: 2 }}>
            Loading layer...
          </Typography>
        </Backdrop>
      )}

      {/* Error Display */}
      {state.error && (
        <Alert
          severity="error"
          sx={{
            position: 'absolute',
            bottom: 16,
            left: 16,
            right: 16,
            zIndex: 1000,
          }}
          onClose={() => actions.setError(null)}
        >
          {state.error}
        </Alert>
      )}
    </Box>
  );
};
