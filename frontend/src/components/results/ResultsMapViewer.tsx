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
    Typography,
} from '@mui/material';
import React, { useMemo, useState } from 'react';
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
import { LayerSelector } from './controls/LayerSelector';
import { OpacityControl } from './controls/OpacityControl';

// Legend component
import { MapLegend, type MapLegendLayer } from './MapLegend';

// Hooks and utilities
import type { ResultItem } from '../../generated/api';
import { createAutoStylingConfig } from '../../utils/LayerStylingConfig';
import { useIndicators, useResultsData, type SelectedLayer } from './hooks';

export interface ResultsMapViewerProps {
  /** Base URL for API requests */
  baseApiUrl: string;
  /** Region to filter results by */
  region?: string;
  /** Available results data - if not provided, will fetch from API */
  results?: ResultItem[];
  /** Initially selected layer (optional) */
  initialSelectedLayer?: SelectedLayer;
  /** Show layer controls (default: true) */
  showControls?: boolean;
  /** Show legend (default: true) */
  showLegend?: boolean;
  /** Legend position */
  legendPosition?:
    | 'top-left'
    | 'top-right'
    | 'bottom-left'
    | 'bottom-right'
    | 'top-center'
    | 'bottom-center';
  /** Enable collapsible legend */
  collapsibleLegend?: boolean;
  /** Show layer names in legend */
  showLayerNames?: boolean;
  /** Component height */
  height?: number | string;
}

export const ResultsMapViewer: React.FC<ResultsMapViewerProps> = ({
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
  // Layer state
  const [selectedLayer, setSelectedLayer] = useState<SelectedLayer | null>(
    initialSelectedLayer || null
  );
  const [mapRef, setMapRef] = useState<MapContainerRef | null>(null);

  // Helper method to fit map to bounds
  const fitMapToBounds = React.useCallback((bounds: [number, number, number, number]) => {
    if (!mapRef) {
      console.warn('Map reference not available for bounds fitting');
      return;
    }

    const mapBounds: [[number, number], [number, number]] = [
      [bounds[0], bounds[1]], // [west, south]
      [bounds[2], bounds[3]], // [east, north]
    ];

    console.log('Fitting map to computed bounds:', mapBounds);

    // Try multiple times with increasing delays to ensure map is ready
    const tryFitBounds = (attempt = 1) => {
      try {
        const map = mapRef.getMap();
        if (map) {
          map.fitBounds(mapBounds, {
            padding: 50,
            duration: 1000,
          });
          console.log('Map bounds fitted successfully on attempt', attempt);
        } else if (attempt < 5) {
          console.log(`Map not ready, retrying in ${attempt * 100}ms (attempt ${attempt})`);
          const timeoutId = setTimeout(() => tryFitBounds(attempt + 1), attempt * 100);
          // Store timeout ID for potential cleanup (though React will handle it on unmount)
          return timeoutId;
        } else {
          console.error('Map reference is null after 5 attempts');
        }
      } catch (error) {
        console.error('Failed to fit map bounds:', error);
      }
      return null;
    };

    return tryFitBounds();
  }, [mapRef]);
  const [isLayerLoading, setIsLayerLoading] = useState(false);
  // UI state: raster opacity (0..1)
  const [rasterOpacity, setRasterOpacity] = useState<number>(1.0);
  // Note: colormap fixed for now (removed control)

  // Data fetching
  const {
    results: fetchedResults,
    isLoading,
    error,
  } = useResultsData({ region });
  const { indicatorNameById } = useIndicators();

  // Use provided results or fetched results
  const results = providedResults || fetchedResults || [];

  // State for deck.gl layers (needed for async layer creation)
  const [deckLayers, setDeckLayers] = useState<Layer[]>([]);

  // Create deck.gl layers directly based on the selected layer
  React.useEffect(() => {
    if (!selectedLayer) {
      setDeckLayers([]);
      setIsLayerLoading(false);
      return;
    }

    // Determine layer type based on file extension
    const path = selectedLayer.result.path.toLowerCase();
    const isRasterFile =
      path.endsWith('.tif') ||
      path.endsWith('.tiff') ||
      path.endsWith('.geotiff');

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

            const toNum = (v: any): number | undefined => {
              const n = typeof v === 'string' ? Number(v) : v;
              return typeof n === 'number' && isFinite(n) ? n : undefined;
            };

            const pickRescale = (
              obj: any
            ): { vmin?: number; vmax?: number } => {
              if (!obj || typeof obj !== 'object') return {};
              // Prefer explicit statistics object when present (our backend returns this shape)
              const statsObj = obj.statistics ?? obj.stats;

              const extractFrom = (
                s: any
              ): { vmin?: number; vmax?: number } => {
                if (!s || typeof s !== 'object') return {};
                const pAny = s.percentiles ?? s.p ?? {};
                const pairs: Array<[any, any]> = [
                  [pAny?.p2, pAny?.p98],
                  [pAny?.['2'], pAny?.['98']],
                  [pAny?.[2], pAny?.[98]],
                  [s?.p2, s?.p98],
                ];
                for (const [lo, hi] of pairs) {
                  const loN = toNum(lo);
                  const hiN = toNum(hi);
                  if (loN != null && hiN != null)
                    return { vmin: loN, vmax: hiN };
                }
                const minN = toNum(s?.min);
                const maxN = toNum(s?.max);
                if (minN != null && maxN != null)
                  return { vmin: minN, vmax: maxN };
                return {};
              };

              // 1) Try info.statistics directly
              const fromStats = extractFrom(statsObj);
              if (fromStats.vmin != null && fromStats.vmax != null)
                return fromStats;

              // 2) Try array-like shapes (some backends return statistics[0] or bands[0])
              const s0 =
                obj.statistics?.[0] ?? obj.bands?.[0] ?? obj.stats ?? obj;
              const fromS0 = extractFrom(s0);
              if (fromS0.vmin != null && fromS0.vmax != null) return fromS0;

              // 3) Finally, try direct fields on the root object
              const rootMin = toNum(obj?.min);
              const rootMax = toNum(obj?.max);
              if (rootMin != null && rootMax != null)
                return { vmin: rootMin, vmax: rootMax };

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
              console.warn(
                'ResultsMapViewer: invalid rescale from /tiles/info; rendering without rescale',
                info
              );
            } else {
              console.debug('ResultsMapViewer: using rescale', { vmin, vmax });
            }
          } catch (err) {
            console.warn(
              'tiles/info fetch failed; proceeding without fixed rescale:',
              err
            );
          }

          // Now create the raster layer with a stable rescale if available
          const controller = new RasterLayerController(normalizedBase, {
            onLoadingChange: (isLoading: boolean) => {
              setIsLayerLoading(isLoading);
            },
          });
          const config: any = {
            id: `raster-${selectedLayer.jobId}`,
            type: 'raster' as const,
            visible: true,
            opacity: rasterOpacity,
            path: selectedLayer.result.path,
            colormap: 'viridis' as const,
            format: 'png' as const,
            // Only include rescale if valid, else let server default
            ...(vmin != null && vmax != null
              ? { rescale: { min: vmin, max: vmax } }
              : {}),
          };
          const layers = controller.createDeckLayers(config);
          setDeckLayers(layers);

          // Fetch bounds and auto-fit to raster data
          getBoundsApiV1TilesBoundsGet({
            url: selectedLayer.result.path
          })
            .then(boundsData => {
              if (
                mapRef &&
                boundsData.west !== undefined &&
                boundsData.south !== undefined &&
                boundsData.east !== undefined &&
                boundsData.north !== undefined
              ) {
                const bounds: [[number, number], [number, number]] = [
                  [boundsData.west, boundsData.south],
                  [boundsData.east, boundsData.north],
                ];

                setTimeout(() => {
                  try {
                    const map = mapRef.getMap();
                    if (map) {
                      map.fitBounds(bounds, {
                        padding: 50,
                        duration: 1000,
                      });
                    }
                  } catch (error) {
                    console.error('Failed to fit bounds:', error);
                  }
                }, 100);
              }
            })
            .catch(error => {
              console.error('Failed to fetch bounds:', error);
              setIsLayerLoading(false);
            });
        })
        .catch(error => {
          console.error('Failed to create raster layers:', error);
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
            onDataLoad: (layerId: string, data: any, format: string, bounds?: [number, number, number, number]) => {
              console.log('Vector data loaded with bounds:', bounds);
              if (bounds) {
                fitMapToBounds(bounds);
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
  }, [selectedLayer]);

  // Live-update opacity without recreating the layer when possible
  React.useEffect(() => {
    if (!selectedLayer) return;
    const path = selectedLayer.result.path.toLowerCase();
    const isRasterFile =
      path.endsWith('.tif') ||
      path.endsWith('.tiff') ||
      path.endsWith('.geotiff');

    const targetId = `${isRasterFile ? 'raster' : 'vector'}-${selectedLayer.jobId}`;
    setDeckLayers(prev =>
      prev.map(l =>
        l.id === targetId ? (l as any).clone({ opacity: rasterOpacity }) : l
      )
    );
  }, [rasterOpacity, selectedLayer]);

  // Legend layers - simplified without layer configurations
  const legendLayers = useMemo((): MapLegendLayer[] => {
    if (!selectedLayer) return [];
    const path = selectedLayer.result.path.toLowerCase();
    const isRasterFile =
      path.endsWith('.tif') ||
      path.endsWith('.tiff') ||
      path.endsWith('.geotiff');

    return [
      {
        id: `layer-${selectedLayer.jobId}`,
        type: isRasterFile ? 'raster' : 'vector',
        visible: true,
        name: selectedLayer.result.name || selectedLayer.result.path,
      },
    ];
  }, [selectedLayer]);

  // Map component
  const mapComponent = (
    <Box sx={{ flex: 1, position: 'relative', minHeight: 0 }}>
      <MapContainer
        ref={setMapRef}
        height="100%"
        layers={deckLayers}
        onError={(error: unknown) => {
          console.error('Map error:', error);
        }}
      />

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
          position={legendPosition}
          collapsible={collapsibleLegend}
          showLayerNames={showLayerNames}
        />
      )}
    </Box>
  );

  // Controls component
  const controlsComponent = showControls && (
    <Box sx={{ p: 2 }}>
      <LayerSelector
        results={results}
        selectedLayer={selectedLayer}
        onLayerChange={setSelectedLayer}
        indicatorNameById={indicatorNameById}
      />
      {/* Layer opacity control (applies to raster or vector base layer) */}
      {selectedLayer && (
        <Box sx={{ mt: 2 }}>
          <OpacityControl
            value={rasterOpacity}
            onChange={setRasterOpacity}
            step={0.05}
          />
        </Box>
      )}
    </Box>
  );

  // Error state
  if (error) {
    return (
      <Box
        sx={{
          height,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
        }}
      >
        <Alert severity="error">Error loading results: {error.message}</Alert>
      </Box>
    );
  }

  // Loading state
  if (isLoading) {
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

  // No data state
  if (results.length === 0) {
    return (
      <Box
        sx={{
          height,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
        }}
      >
        <Alert severity="info">
          <Typography>
            {region
              ? `No results available for region "${region}"`
              : 'No results available'}
          </Typography>
        </Alert>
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

export default ResultsMapViewer;
