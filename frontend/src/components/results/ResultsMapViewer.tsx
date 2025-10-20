/**
 * Modular Results Map Viewer - Main orchestrator component
 *
 * This component implements a clean, modular architecture with separation of concerns:
 * - MapContainer handles map rendering and layer management
 * - Layer components handle their own data fetching and visualization
 * - Control components manage configuration state
 * - Legend component displays layer information
 */
import type { Layer } from '@deck.gl/core';
import {
    Alert,
    Backdrop,
    Box,
    CircularProgress,
    Container,
    LinearProgress,
    Paper,
    Stack,
    Typography,
} from '@mui/material';
import { useTheme } from '@mui/material/styles';
import { useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useTileStatistics } from '../../hooks/useTileMetadata';
import { useToast } from '../../hooks/useToast';
import { queryKeys } from '../../utils/queryKeys';

// Map components
import {
    MapContainer,
    type MapContainerRef,
} from '../../spatial/components/MapContainer';

// Control components
import { ColorMapControl } from './controls/ColorMapControl';
import { LayerSelector } from './controls/LayerSelector';
import { OpacityControl } from './controls/OpacityControl';

// Map controls
import { FitToBoundsControl } from '../../spatial/controls/FitToBoundsControl';

// Legend component
import { MapLegend, type MapLegendLayer } from './MapLegend';

// Hooks and utilities
import type { ResultItem } from '../../generated/api';
import { useActiveProjectName } from '../../hooks/useActiveProjectName';
import { useCurrentRegion } from '../../hooks/useCurrentRegion';
import { useProjectTransition } from '../../hooks/useProjectTransition';
import { createAutoStylingConfig } from '../../utils/LayerStylingConfig';
import type { ColormapName } from '../common/colormaps';
import { useIndicators, type SelectedLayer } from './hooks';

/**
 * Determine if layer is raster based on file extension
 */
const isRasterLayer = (path: string): boolean => {
  const lower = path.toLowerCase();
  return (
    lower.endsWith('.tif') ||
    lower.endsWith('.tiff') ||
    lower.endsWith('.geotiff')
  );
};

export interface ResultsMapViewerProps {
  /** Base URL for API requests */
  baseApiUrl: string;
  /** Task ID to filter results by */
  jobId?: string | null;
  /** Pre-fetched results to render (preferred). If provided, component will not fetch. */
  results?: ResultItem[];
  /** Show layer controls (default: true) */
  showControls?: boolean;
  /** Show legend (default: true) */
  showLegend?: boolean;
  /** Component height */
  height?: number | string;
}

export function ResultsMapViewer({
  baseApiUrl,
  jobId,
  results: providedResults,
  showControls = true,
  showLegend = true,
  height = 600,
}: ResultsMapViewerProps) {
  // Get MUI theme for button styling
  const theme = useTheme();

  // Layer state
  const [selectedLayer, setSelectedLayer] = useState<SelectedLayer | null>(
    null
  );

  // ADD THIS:
  const [mapBounds, setMapBounds] = useState<[[number, number], [number, number]] | null>(null);

  const { isTransitioning } = useProjectTransition();
  const activeProject = useActiveProjectName();

  // Cache for bounds by taskId to avoid redundant API calls
  const boundsCache = useRef<Map<string, [[number, number], [number, number]]>>(
    new Map()
  );


  // Handler to manually fit to current layer bounds
  const handleFitToLayer = useCallback(() => {
    if (!selectedLayer) return;
    const cachedBounds = boundsCache.current.get(selectedLayer.jobId);
    if (cachedBounds) {
      setMapBounds(cachedBounds);
    }
  }, [selectedLayer]);

  // Create MapLibre control for fit-to-bounds button (overlaid on map)
  const fitToBoundsControl = useMemo(() => {
    if (!selectedLayer) return [];

    return [
      {
        control: new FitToBoundsControl({
          onFit: handleFitToLayer,
          theme: {
            backgroundColor:
              theme.palette.mode === 'dark'
                ? 'rgba(30, 30, 30, 0.95)'
                : 'rgba(255, 255, 255, 0.95)',
            iconColor:
              theme.palette.mode === 'dark'
                ? 'rgba(255, 255, 255, 0.87)'
                : 'rgba(0, 0, 0, 0.87)',
            hoverBackgroundColor:
              theme.palette.mode === 'dark'
                ? 'rgba(40, 40, 40, 1)'
                : 'rgba(255, 255, 255, 1)',
          },
        }),
        position: 'top-right' as const,
      },
    ];
  }, [selectedLayer, handleFitToLayer, theme.palette.mode]);

  // Memoize map interactions to prevent unnecessary effect re-runs
  const mapInteractions = useMemo(
    () => ({
      dragPan: true,
      scrollZoom: true,
      dragRotate: true,
      keyboard: true,
      doubleClickZoom: true,
      touchZoomRotate: true,
    }),
    []
  );

  // Memoize error handler
  const handleMapError = useCallback((error: unknown) => {
    console.error('Map error:', error);
  }, []);

  const [isLayerLoading, setIsLayerLoading] = useState(false);
  // UI state: raster opacity (0..1)
  const [rasterOpacity, setRasterOpacity] = useState<number>(1.0);
  // UI state: colormap selection
  const [selectedColormap, setSelectedColormap] =
    useState<ColormapName>('viridis');

  // Map ref for imperative operations
  const mapRef = useRef<MapContainerRef>(null);

  // Get current region from settings
  const { currentRegion } = useCurrentRegion();

  // Data source: prefer parent-provided results; fall back to empty array for predictable behavior
  const results = useMemo(() => providedResults ?? [], [providedResults]);
  const { indicatorNameById } = useIndicators();

  // Use React Query for tile metadata
  const {
    rescale: tileRescale,
    bounds: tileBounds,
    error: metadataError,
  } = useTileStatistics(selectedLayer?.result.path || '', baseApiUrl);

  // Toast notifications
  const { showError } = useToast();
  const queryClient = useQueryClient();

  // Show error notification for metadata failures
  useEffect(() => {
    if (metadataError) {
      showError('Failed to load tile metadata', {
        action: {
          label: 'Retry',
          onClick: () => {
            if (selectedLayer?.result.path) {
              queryClient.invalidateQueries({
                queryKey: queryKeys.tiles.metadata(selectedLayer.result.path),
              });
            }
          },
        },
      });
    }
  }, [metadataError, showError, queryClient, selectedLayer]);

  // State for deck.gl layers (needed for async layer creation)
  const [deckLayersState, setDeckLayersState] = useState<Layer[]>([]);

  // Debug: Log layer changes
  useEffect(() => {
    console.log('🗺️ [ResultsMapViewer] Deck layers state changed:', {
      count: deckLayersState.length,
      layers: deckLayersState.map(l => ({
        id: l.id,
        type: l.constructor.name,
        visible: l.props.visible,
        opacity: l.props.opacity,
        extent: l.props.extent
      }))
    });
  }, [deckLayersState]);

  // Create deck layers when dependencies change
  useEffect(() => {
    console.log('🗺️ [Layer Creation] Effect triggered:', {
      hasSelectedLayer: !!selectedLayer,
      selectedColormap,
      hasTileBounds: !!tileBounds,
      hasTileRescale: !!tileRescale,
      rasterOpacity
    });

    if (!selectedLayer) {
      console.log('🗺️ [Layer Creation] No selectedLayer, clearing layers');
      setDeckLayersState([]);
      setIsLayerLoading(false);
      return;
    }

    console.log('🗺️ [Layer Creation] Creating layers for:', {
      jobId: selectedLayer.jobId,
      path: selectedLayer.result.path,
      colormap: selectedColormap,
    });

    // Set loading state when colormap changes
    setIsLayerLoading(true);

    // Determine layer type based on file extension
    const isRasterFile = isRasterLayer(selectedLayer.result.path);
    console.log(
      '🗺️ [Layer Creation] Layer type:',
      isRasterFile ? 'raster' : 'vector'
    );

    if (isRasterFile) {
      // For raster files, wait for bounds to be available
      if (!tileBounds || !Array.isArray(tileBounds) || tileBounds.length !== 2) {
        console.log('🗺️ [Layer Creation] Raster layer waiting for bounds:', {
          hasTileBounds: !!tileBounds,
          tileBoundsType: typeof tileBounds,
          isArray: Array.isArray(tileBounds),
          length: tileBounds?.length
        });
        return;
      }

      // Import and use RasterLayerController dynamically
      import('./layers/RasterLayerController')
        .then(async ({ RasterLayerController }) => {
          console.log(
            '🗺️ [Layer Creation] RasterLayerController imported successfully'
          );
          // Normalize baseApiUrl to absolute (supports '/api/v1' too)
          const normalizeBase = (u: string) => {
            try {
              return new URL(u, window.location.origin)
                .toString()
                .replace(/\/+$/, '');
            } catch {
              return u;
            }
          };
          const normalizedBase = normalizeBase(baseApiUrl);
          console.log(
            '🗺️ [Layer Creation] Normalized base URL:',
            normalizedBase
          );

          // Now create the raster layer with React Query rescale
          const controller = new RasterLayerController(normalizedBase, {
            onLoadingChange: (isLoading: boolean) => {
              console.log(
                '🗺️ [Layer Creation] Loading state changed:',
                isLoading
              );
              setIsLayerLoading(isLoading);
            },
          });
          const config = {
            id: `raster-${selectedLayer.jobId}-${selectedColormap}`, // Include colormap in ID to force new layer
            type: 'raster' as const,
            visible: true,
            opacity: rasterOpacity,
            path: selectedLayer.result.path,
            colormap: selectedColormap,
            format: 'png' as const,
            // Use React Query rescale if available
            ...(tileRescale ? { rescale: tileRescale } : {}),
            // Add bounds if available (convert from [[west,south],[east,north]] to [west,south,east,north])
            ...(tileBounds && Array.isArray(tileBounds) && tileBounds.length === 2 ? {
              bounds: [tileBounds[0][0], tileBounds[0][1], tileBounds[1][0], tileBounds[1][1]] as [number, number, number, number]
            } : {}),
          };

          console.log('🗺️ [Layer Creation] Config created:', {
            ...config,
            bounds: config.bounds ? `[${config.bounds[0]}, ${config.bounds[1]}, ${config.bounds[2]}, ${config.bounds[3]}]` : 'undefined'
          });

          // For colormap changes, always recreate layers to ensure visual update
          const layers = controller.createDeckLayers(config);
          console.log('🗺️ [Layer Creation] Layers created:', {
            count: layers.length,
            layers: layers.map(l => ({
              id: l.id,
              type: l.constructor.name,
              visible: l.props.visible,
              opacity: l.props.opacity,
              extent: l.props.extent
            })),
          });
          setDeckLayersState(layers);
          setIsLayerLoading(false);
        })
        .catch(error => {
          console.error('❌ Failed to create raster layers:', error);
          setDeckLayersState([]);
          setIsLayerLoading(false);
        });
    } else {
      // Assume vector layer for other formats
      import('./layers/VectorLayerController')
        .then(({ VectorLayerController }) => {
          console.log(
            '🗺️ [Layer Creation] VectorLayerController imported successfully'
          );
          // Create auto-styling configuration based on layer name
          const autoStyleConfig = createAutoStylingConfig(
            selectedLayer.result.name || ''
          );

          const config = {
            id: `vector-${selectedLayer.jobId}`,
            type: 'vector' as const,
            visible: true,
            opacity: rasterOpacity,
            path: selectedLayer.result.path,
            format: 'geojson' as const, // Use GeoJSON to avoid URL length issues

            // Auto-styling configuration
            autoStyle: autoStyleConfig,

            // Fallback manual styling (will be overridden by auto-styling)
            style: {
              fillColor: [74, 144, 226, 180] as [
                number,
                number,
                number,
                number,
              ],
              lineColor: [255, 255, 255, 255] as [
                number,
                number,
                number,
                number,
              ],
              lineWidth: 1,
              filled: true,
              stroked: true,
            },
          };

          console.log('🗺️ [Layer Creation] Vector config created:', config);

          const controller = new VectorLayerController(baseApiUrl, {
            onLoadingChange: (isLoading: boolean) => {
              console.log(
                '🗺️ [Layer Creation] Vector loading state changed:',
                isLoading
              );
              setIsLayerLoading(isLoading);
            },
            onDataLoad: (
              _layerId: string,
              _data: unknown,
              _format: string,
              bounds?: [number, number, number, number]
            ) => {
              console.log(
                '🗺️ [Layer Creation] Vector data loaded, bounds:',
                bounds
              );
              if (bounds) {
                const mapBounds: [[number, number], [number, number]] = [
                  [bounds[0], bounds[1]], // [west, south]
                  [bounds[2], bounds[3]], // [east, north]
                ];
                boundsCache.current.set(selectedLayer.jobId, mapBounds);

                // Set reactive bounds - MapContainer will handle timing
                setMapBounds(mapBounds);
              }
            },
            onStyleUpdate: () => {
              console.log('🗺️ [Layer Creation] Style updated');
              // This will be handled by the useEffect dependency
            },
          });

          try {
            const layers = controller.createDeckLayers(config);
            console.log('🗺️ [Layer Creation] Vector layers created:', {
              count: layers.length,
              layers: layers.map(l => ({ id: l.id, type: l.constructor.name })),
            });
            setDeckLayersState(layers);
            setIsLayerLoading(false);
          } catch (error) {
            console.error('❌ Failed to create vector layers:', error);
            setDeckLayersState([]);
            setIsLayerLoading(false);
          }
        })
        .catch(error => {
          console.error('❌ Failed to import vector layers:', error);
          setDeckLayersState([]);
          setIsLayerLoading(false);
        });
    }
  }, [selectedLayer, selectedColormap, baseApiUrl, rasterOpacity, tileBounds, tileRescale]);

  // Reset selection and cached bounds only when the project actually changes
  const prevProjectRef = useRef<string | null>(null);
  useEffect(() => {
    if (!activeProject) return;
    const prev = prevProjectRef.current;
    if (prev && prev !== activeProject) {
      setSelectedLayer(null);
      boundsCache.current.clear();
    }
    prevProjectRef.current = activeProject;
  }, [activeProject]);

  // Clear on transition start (rising edge) only
  const prevTransitioningRef = useRef<boolean>(false);
  useEffect(() => {
    const wasTransitioning = prevTransitioningRef.current;
    if (!wasTransitioning && isTransitioning) {
      setSelectedLayer(null);
      boundsCache.current.clear();
    }
    prevTransitioningRef.current = isTransitioning;
  }, [isTransitioning]);

  // Update map bounds when tile bounds become available
  useEffect(() => {
    console.log('🗺️ [ResultsMapViewer] Bounds effect triggered:', {
      hasSelectedLayer: !!selectedLayer,
      tileBounds,
      tileBoundsType: typeof tileBounds,
      isArray: Array.isArray(tileBounds),
      length: tileBounds?.length
    });

    if (selectedLayer && tileBounds && Array.isArray(tileBounds) && tileBounds.length === 2) {
      // tileBounds is already in the correct format: [[west, south], [east, north]]
      const boundsArray: [[number, number], [number, number]] = tileBounds;

      console.log('🗺️ [ResultsMapViewer] Setting map bounds:', boundsArray);

      // Cache for manual fit button
      boundsCache.current.set(selectedLayer.jobId, boundsArray);

      // Set reactive bounds - MapContainer will handle timing
      setMapBounds(boundsArray);
    } else if (!selectedLayer) {
      console.log('🗺️ [ResultsMapViewer] No selected layer, clearing bounds');
      setMapBounds(null);
    } else {
      console.log('🗺️ [ResultsMapViewer] Bounds not ready:', {
        hasSelectedLayer: !!selectedLayer,
        hasTileBounds: !!tileBounds,
        boundsLength: tileBounds?.length,
        tileBounds: tileBounds
      });
    }
  }, [selectedLayer, tileBounds]);

  // Live-update opacity without recreating the layer when possible
  useEffect(() => {
    if (!selectedLayer) return;

    // Only update opacity, don't recreate layers
    setDeckLayersState(prev => {
      if (prev.length === 0) return prev;

      return prev.map(l => {
        if (l.id.includes(selectedLayer.jobId)) {
          return l.clone({ opacity: rasterOpacity }) as Layer;
        }
        return l;
      });
    });
  }, [rasterOpacity, selectedLayer]);

  // Legend layers - simplified without layer configurations
  const legendLayers = useMemo((): MapLegendLayer[] => {
    if (!selectedLayer) return [];
    const isRasterFile = isRasterLayer(selectedLayer.result.path);

    return [
      {
        id: `layer-${selectedLayer.jobId}`,
        type: isRasterFile ? 'raster' : 'vector',
        visible: true,
        name: selectedLayer.result.name || selectedLayer.result.path,
      },
    ];
  }, [selectedLayer]);

  if (isTransitioning || !activeProject) {
    return (
      <Box
        sx={{
          height,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
        }}
      >
        <Alert severity="info">Preparing view...</Alert>
      </Box>
    );
  }

  // Map component
  const mapComponent = (
    <Box sx={{ flex: 1, position: 'relative', minHeight: 0 }}>
      <Box
        sx={{
          height: '100%',
          '& *': {
            transition: 'none !important',
            animation: 'none !important',
          },
        }}
      >
        <MapContainer
          ref={mapRef}
          height="100%"
          layers={deckLayersState}
          zoom={11}

          // ADD THESE:
          bounds={mapBounds}
          autoFitBounds={true}
          fitDurationMs={1000}

          controls={fitToBoundsControl}
          interactions={mapInteractions}
          onError={handleMapError}
          onReady={() => {
            console.log('🗺️ [ResultsMapViewer] Map is ready for layers');
            // Debug: Log map viewport and layers
            if (mapRef.current) {
              const map = mapRef.current.getMap();
              if (map) {
                const bounds = map.getBounds();
                console.log('🗺️ [ResultsMapViewer] Map viewport bounds:', {
                  west: bounds.getWest(),
                  south: bounds.getSouth(),
                  east: bounds.getEast(),
                  north: bounds.getNorth()
                });
                console.log('🗺️ [ResultsMapViewer] Map zoom:', map.getZoom());
                console.log('🗺️ [ResultsMapViewer] Map center:', map.getCenter());
              }
            }
          }}
        />
      </Box>

      {/* Tile loading progress indicator */}
      {isLayerLoading && (
        <LinearProgress
          sx={{
            position: 'absolute',
            top: 0,
            left: 0,
            right: 0,
            zIndex: 1001,
          }}
        />
      )}

      {/* Minimal loading overlay */}
      <Backdrop
        sx={{
          position: 'absolute',
          top: 0,
          left: 0,
          right: 0,
          bottom: 0,
          zIndex: 1000,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
        }}
        open={isLayerLoading}
      >
        <CircularProgress size={48} thickness={6} />
      </Backdrop>

      {/* External Legend */}
      {showLegend && (
        <MapLegend
          layers={legendLayers}
          position="top-right"
          collapsible={true}
          showLayerNames={true}
        />
      )}
    </Box>
  );

  // Controls component
  const controlsComponent = showControls && (
    <Paper
      elevation={0}
      sx={{
        borderBottom: 1,
        borderColor: 'divider',
        bgcolor: 'background.paper',
        position: 'sticky',
        top: 0,
        zIndex: 10,
        mt: 1, // Add margin top for breathing room below top bar
      }}
    >
      <Container maxWidth="xl" disableGutters>
        <Box
          sx={{
            px: { xs: 2, sm: 3 }, // Responsive horizontal padding
            py: { xs: 1.5, sm: 2 }, // Compact vertical padding
          }}
        >
          <Stack
            direction={{ xs: 'column', md: 'row' }} // Stack on mobile, row on desktop
            spacing={{ xs: 2, md: 2 }}
            alignItems={{ xs: 'stretch', md: 'center' }} // Center align on desktop
            sx={{
              '& > *': {
                flex: { xs: '0 0 auto', md: '1 1 0' }, // Equal width on desktop
                minWidth: { xs: '100%', md: 0 },
              },
            }}
          >
            {/* Indicator Selector - Always visible */}
            <Box>
              <LayerSelector
                results={results}
                selectedLayer={selectedLayer}
                onLayerChange={setSelectedLayer}
                indicatorNameById={indicatorNameById}
                size="small"
                fullWidth
              />
            </Box>

            {/* Colormap Control - Disabled for vector layers */}
            {selectedLayer && (
              <Box>
                <ColorMapControl
                  value={selectedColormap}
                  onChange={setSelectedColormap}
                  size="small"
                  fullWidth
                  disabled={!isRasterLayer(selectedLayer.result.path)}
                />
              </Box>
            )}

            {/* Opacity Control - Always visible when layer selected */}
            {selectedLayer && (
              <Box>
                <OpacityControl
                  value={rasterOpacity}
                  onChange={setRasterOpacity}
                  step={0.05}
                  size="small"
                  maxWidth={undefined} // Let it flex with container
                />
              </Box>
            )}
          </Stack>
        </Box>
      </Container>
    </Paper>
  );

  // Loading state (when no results provided yet)
  if (results === undefined) {
    return (
      <Box
        sx={{
          height,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
        }}
      >
        <CircularProgress />
        <Typography sx={{ ml: 2 }}>Loading results...</Typography>
      </Box>
    );
  }

  // No data state → show helpful message
  if (results.length === 0) {
    return (
      <Box
        sx={{
          height,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          flexDirection: 'column',
          gap: 2,
        }}
      >
        <Typography variant="h6" color="text.secondary">
          No results available
        </Typography>
        <Typography variant="body2" color="text.secondary">
          Run some indicators to generate results that can be visualized here.
        </Typography>
      </Box>
    );
  }

  // Main layout
  return (
    <Box
      sx={{
        height,
        display: 'flex',
        flexDirection: 'column',
        overflow: 'hidden',
      }}
    >
      {/* Controls at top */}
      {controlsComponent}

      {/* Map container */}
      {mapComponent}
    </Box>
  );
}
