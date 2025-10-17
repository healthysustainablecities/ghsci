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
    Paper,
    Stack,
    Typography,
} from '@mui/material';
import { useTheme } from '@mui/material/styles';
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
    getBoundsApiV1TilesBoundsGet,
    getInfoApiV1TilesInfoGet
} from '../../generated/api';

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
  return lower.endsWith('.tif') || lower.endsWith('.tiff') || lower.endsWith('.geotiff');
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

export const ResultsMapViewer: React.FC<ResultsMapViewerProps> = ({
  baseApiUrl,
  jobId,
  results: providedResults,
  showControls = true,
  showLegend = true,
  height = 600,
}) => {
  // Get MUI theme for button styling
  const theme = useTheme();

  // Layer state
  const [selectedLayer, setSelectedLayer] = useState<SelectedLayer | null>(null);
  const { isTransitioning } = useProjectTransition();
  const activeProject = useActiveProjectName();

  // Cache for bounds by taskId to avoid redundant API calls
  const boundsCache = useRef<Map<string, [[number, number], [number, number]]>>(new Map());

  // Helper function to fit map to bounds (used by both manual and automatic fitting)
  const fitMapToBounds = useCallback((bounds: [[number, number], [number, number]]) => {
    if (!mapRef.current) return;
    mapRef.current.fitTo({ bounds }, {
      padding: 24,
      duration: 1000
    });
  }, []);

  // Handler to manually fit to current layer bounds
  const handleFitToLayer = useCallback(() => {
    if (!selectedLayer) return;
    const cachedBounds = boundsCache.current.get(selectedLayer.jobId);
    if (cachedBounds) {
      fitMapToBounds(cachedBounds);
    }
  }, [selectedLayer, fitMapToBounds]);

  // Create MapLibre control for fit-to-bounds button (overlaid on map)
  const fitToBoundsControl = useMemo(() => {
    if (!selectedLayer) return [];

    return [{
      control: new FitToBoundsControl({
        onFit: handleFitToLayer,
        theme: {
          backgroundColor: theme.palette.mode === 'dark'
            ? 'rgba(30, 30, 30, 0.95)'
            : 'rgba(255, 255, 255, 0.95)',
          iconColor: theme.palette.mode === 'dark'
            ? 'rgba(255, 255, 255, 0.87)'
            : 'rgba(0, 0, 0, 0.87)',
          hoverBackgroundColor: theme.palette.mode === 'dark'
            ? 'rgba(40, 40, 40, 1)'
            : 'rgba(255, 255, 255, 1)'
        }
      }),
      position: 'top-right' as const
    }];
  }, [selectedLayer, handleFitToLayer, theme.palette.mode]);

  const [isLayerLoading, setIsLayerLoading] = useState(false);
  // UI state: raster opacity (0..1)
  const [rasterOpacity, setRasterOpacity] = useState<number>(1.0);
  // UI state: colormap selection
  const [selectedColormap, setSelectedColormap] = useState<ColormapName>('viridis');


  // Map ref for imperative operations
  const mapRef = useRef<MapContainerRef>(null);

  // Get current region from settings
  const { currentRegion } = useCurrentRegion();


  // Data source: prefer parent-provided results; fall back to undefined which shows loading/empty states controlled here
  const results = useMemo(() => providedResults, [providedResults]);
  const { indicatorNameById } = useIndicators();



  // State for deck.gl layers (needed for async layer creation)
  const [deckLayers, setDeckLayers] = useState<Layer[]>([]);

  // Create deck.gl layers directly based on the selected layer
  useEffect(() => {
    if (!selectedLayer) {
      setDeckLayers([]);
      setIsLayerLoading(false);
      return;
    }

    // Set loading state when colormap changes
    setIsLayerLoading(true);

    // Determine layer type based on file extension
    const isRasterFile = isRasterLayer(selectedLayer.result.path);

    if (isRasterFile) {
      // Import and use RasterLayerController dynamically
      import('./layers/RasterLayerController')
        .then(async ({ RasterLayerController }) => {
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

          // First fetch /tiles/info to obtain a stable rescale (avoid initial unscaled render)
          let vmin: number | undefined;
          let vmax: number | undefined;
          try {
            const info = await getInfoApiV1TilesInfoGet({
              url: selectedLayer.result.path
            });

            const toNum = (v: unknown): number | undefined => {
              const n = typeof v === 'string' ? Number(v) : v;
              return typeof n === 'number' && isFinite(n) ? n : undefined;
            };

            const pickRescale = (obj: unknown): { vmin?: number; vmax?: number } => {
              if (!obj || typeof obj !== 'object') return {};
              const objRecord = obj as Record<string, unknown>;
              const statsObj = objRecord.statistics ?? objRecord.stats;

              const extractFrom = (s: unknown): { vmin?: number; vmax?: number } => {
                if (!s || typeof s !== 'object') return {};
                const sRecord = s as Record<string, unknown>;
                const pAny = sRecord.percentiles ?? sRecord.p ?? {};
                const pRecord = pAny as Record<string, unknown>;
                const pairs: Array<[unknown, unknown]> = [
                  [pRecord?.p2, pRecord?.p98],
                  [pRecord?.['2'], pRecord?.['98']],
                  [pRecord?.[2], pRecord?.[98]],
                  [sRecord?.p2, sRecord?.p98],
                ];
                for (const [lo, hi] of pairs) {
                  const loN = toNum(lo);
                  const hiN = toNum(hi);
                  if (loN != null && hiN != null) return { vmin: loN, vmax: hiN };
                }
                const minN = toNum(sRecord?.min);
                const maxN = toNum(sRecord?.max);
                if (minN != null && maxN != null) return { vmin: minN, vmax: maxN };
                return {};
              };

              const fromStats = extractFrom(statsObj);
              if (fromStats.vmin != null && fromStats.vmax != null) return fromStats;

              const s0 = (objRecord.statistics as unknown[])?.[0] ??
                         (objRecord.bands as unknown[])?.[0] ??
                         objRecord.stats ??
                         objRecord;
              const fromS0 = extractFrom(s0);
              if (fromS0.vmin != null && fromS0.vmax != null) return fromS0;

              const rootMin = toNum(objRecord?.min);
              const rootMax = toNum(objRecord?.max);
              if (rootMin != null && rootMax != null) return { vmin: rootMin, vmax: rootMax };

              return {};
            };

            const picked = pickRescale(info);
            vmin = picked.vmin;
            vmax = picked.vmax;
            if (
              vmin == null ||
              vmax == null ||
              !isFinite(vmin) ||
              !isFinite(vmax) ||
              vmax <= vmin
            ) {
              vmin = undefined;
              vmax = undefined;
              // Invalid rescale from /tiles/info; rendering without rescale
            } else {
              // Using rescale values
            }
          } catch {
            // Tiles/info fetch failed; proceeding without fixed rescale
          }

          // Now create the raster layer with a stable rescale if available
          const controller = new RasterLayerController(normalizedBase, {
            onLoadingChange: (isLoading: boolean) => {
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
            // Only include rescale if valid, else let server default
            ...(vmin != null && vmax != null
              ? { rescale: { min: vmin, max: vmax } }
              : {}),
          };

          // For colormap changes, always recreate layers to ensure visual update
          const layers = controller.createDeckLayers(config);
          setDeckLayers(layers);

          // Check cache first
          const cachedBounds = boundsCache.current.get(selectedLayer.jobId);

          if (cachedBounds) {
            // Use cached bounds immediately
            setIsLayerLoading(false);
          } else {
            // Fetch bounds and cache them
            getBoundsApiV1TilesBoundsGet({
              url: selectedLayer.result.path
            })
              .then((boundsData: unknown) => {
                const data = boundsData as { west?: number; south?: number; east?: number; north?: number };
                if (
                  data.west !== undefined &&
                  data.south !== undefined &&
                  data.east !== undefined &&
                  data.north !== undefined
                ) {
                  const bounds: [[number, number], [number, number]] = [
                    [data.west, data.south],
                    [data.east, data.north],
                  ];
                  boundsCache.current.set(selectedLayer.jobId, bounds);

                  // Auto-fit to bounds after they're loaded
                  fitMapToBounds(bounds);
                }
                setIsLayerLoading(false);
              })
              .catch((err: Error) => {
                console.error('❌ Failed to fetch bounds:', err);
                setIsLayerLoading(false);
              });
          }
        })
        .catch(error => {
          console.error('❌ Failed to create raster layers:', error);
          setDeckLayers([]);
          setIsLayerLoading(false);
        });
    } else {
      // Assume vector layer for other formats
      import('./layers/VectorLayerController')
        .then(({ VectorLayerController }) => {
          // Create auto-styling configuration based on layer name
          const autoStyleConfig = createAutoStylingConfig(selectedLayer.result.name || '');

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

          const controller = new VectorLayerController(baseApiUrl, {
            onLoadingChange: (isLoading: boolean) => {
              setIsLayerLoading(isLoading);
            },
            onDataLoad: (_layerId: string, _data: unknown, _format: string, bounds?: [number, number, number, number]) => {
              if (bounds) {
                const mapBounds: [[number, number], [number, number]] = [
                  [bounds[0], bounds[1]], // [west, south]
                  [bounds[2], bounds[3]], // [east, north]
                ];
                boundsCache.current.set(selectedLayer.jobId, mapBounds);

                // Auto-fit to bounds after they're loaded
                fitMapToBounds(mapBounds);
              }
            },
            onStyleUpdate: () => {
              try {
                const refreshed = controller.createDeckLayers(config);
                setDeckLayers(refreshed);
              } catch (err) {
                console.error('Failed to refresh vector layers after style update:', err);
              }
            }
          });

          try {
            const layers = controller.createDeckLayers(config);
            setDeckLayers(layers);
          } catch (error) {
            console.error('Failed to create vector layers:', error);
            setDeckLayers([]);
            setIsLayerLoading(false);
          }
        })
        .catch(error => {
          console.error('Failed to create vector layers:', error);
          setDeckLayers([]);
          setIsLayerLoading(false);
        });
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedLayer, selectedColormap, baseApiUrl]);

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

  // Auto-fit map to layer bounds when layer is selected
  useEffect(() => {
    if (!selectedLayer || !mapRef.current) return;

    // Check if bounds are already cached
    const cachedBounds = boundsCache.current.get(selectedLayer.jobId);
    if (cachedBounds) {
      fitMapToBounds(cachedBounds);
    }
  }, [selectedLayer, fitMapToBounds]);

  // Live-update opacity without recreating the layer when possible
  useEffect(() => {
    if (!selectedLayer) return;

    // Only update opacity, don't recreate layers
    setDeckLayers(prev => {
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
      <Box sx={{
        height: '100%',
        '& *': {
          transition: 'none !important',
          animation: 'none !important',
        }
      }}>
        <MapContainer
          ref={mapRef}
          height="100%"
          layers={deckLayers}
          zoom={11}
          controls={fitToBoundsControl}
          interactions={{
            dragPan: true,
            scrollZoom: true,
            dragRotate: true,
            keyboard: true,
            doubleClickZoom: true,
            touchZoomRotate: true,
          }}
          onError={(error: unknown) => {
            console.error('Map error:', error);
          }}
        />
      </Box>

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
        <Box sx={{
          px: { xs: 2, sm: 3 },  // Responsive horizontal padding
          py: { xs: 1.5, sm: 2 }, // Compact vertical padding
        }}>
          <Stack
            direction={{ xs: 'column', md: 'row' }}  // Stack on mobile, row on desktop
            spacing={{ xs: 2, md: 2 }}
            alignItems={{ xs: 'stretch', md: 'center' }}  // Center align on desktop
            sx={{
              '& > *': {
                flex: { xs: '0 0 auto', md: '1 1 0' },  // Equal width on desktop
                minWidth: { xs: '100%', md: 0 }
              }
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
                  maxWidth={undefined}  // Let it flex with container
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
};
