/**
 * Enhanced Map Legend component with positioning and multi-layer support
 */
import { ExpandLess, ExpandMore } from '@mui/icons-material';
import { Box, Collapse, IconButton, Paper, Stack } from '@mui/material';
import { useState } from 'react';
import Legend, { type LegendProps } from '../common/Legend';

export interface MapLegendLayer {
  /** Unique identifier for the layer */
  id: string;
  /** Layer type */
  type: 'raster' | 'vector';
  /** Whether the layer is visible */
  visible?: boolean;
  /** Legend configuration for this layer */
  legend?: LegendProps;
  /** Display name for the layer */
  name?: string;
}

export interface MapLegendProps {
  /** Array of layers to display legends for */
  layers: MapLegendLayer[];
  /** Position on the map */
  position?:
    | 'top-left'
    | 'top-right'
    | 'bottom-left'
    | 'bottom-right'
    | 'top-center'
    | 'bottom-center';
  /** Custom positioning styles */
  style?: React.CSSProperties;
  /** Maximum width for the legend container */
  maxWidth?: number;
  /** Whether the legend can be collapsed */
  collapsible?: boolean;
  /** Initial collapsed state */
  defaultCollapsed?: boolean;
  /** Background elevation */
  elevation?: number;
  /** Whether to show layer names */
  showLayerNames?: boolean;
  /** Whether to use compact spacing */
  dense?: boolean;
}

/**
 * MapLegend component for displaying positioned legends on maps
 *
 * This component is designed to be positioned absolutely over a map
 * and can display legends for multiple layers with collapsible functionality.
 */
export function MapLegend({
  layers,
  position = 'top-center',
  style,
  maxWidth = 300,
  collapsible = false,
  defaultCollapsed = false,
  elevation = 2,
  showLayerNames = false,
  dense = true,
}: MapLegendProps) {
  const [collapsed, setCollapsed] = useState(defaultCollapsed);

  // Filter to only visible layers with legend configuration
  const visibleLayers = layers.filter(
    layer => layer.visible !== false && layer.legend
  );

  // Don't render if no visible layers
  if (visibleLayers.length === 0) return null;

  // Position styles mapping
  const positionStyles: Record<string, React.CSSProperties> = {
    'top-left': { top: 10, left: 10 },
    'top-right': { top: 10, right: 10 },
    'top-center': { top: 10, left: '50%', transform: 'translateX(-50%)' },
    'bottom-left': { bottom: 10, left: 10 },
    'bottom-right': { bottom: 10, right: 10 },
    'bottom-center': { bottom: 10, left: '50%', transform: 'translateX(-50%)' },
  };

  const shouldShowCollapseButton = collapsible && visibleLayers.length > 0;

  return (
    <Paper
      elevation={elevation}
      sx={{
        position: 'absolute',
        zIndex: 1000,
        maxWidth,
        minWidth: 200,
        ...positionStyles[position],
        ...style,
      }}
    >
      {/* Header with collapse button */}
      {shouldShowCollapseButton && (
        <Box
          sx={{
            display: 'flex',
            justifyContent: 'flex-end',
            p: dense ? 0.5 : 1,
            pb: 0,
          }}
        >
          <IconButton
            size="small"
            onClick={() => setCollapsed(!collapsed)}
            aria-label={collapsed ? 'Expand legend' : 'Collapse legend'}
          >
            {collapsed ? <ExpandMore /> : <ExpandLess />}
          </IconButton>
        </Box>
      )}

      {/* Legend content */}
      <Collapse in={!collapsed}>
        <Box sx={{ p: dense ? 1 : 1.5 }}>
          <Stack spacing={dense ? 1 : 1.5}>
            {visibleLayers.map(layer => (
              <Box key={layer.id}>
                {/* Layer name (optional) */}
                {showLayerNames && layer.name && (
                  <Box sx={{ mb: dense ? 0.5 : 1 }}>
                    <Box
                      component="div"
                      sx={{
                        fontSize: dense ? 11 : 12,
                        fontWeight: 500,
                        color: 'text.primary',
                        opacity: 0.9,
                      }}
                    >
                      {layer.name}
                    </Box>
                  </Box>
                )}

                {/* Legend component */}
                {layer.legend && (
                  <Legend {...layer.legend} elevation={0} border={false} />
                )}
              </Box>
            ))}
          </Stack>
        </Box>
      </Collapse>
    </Paper>
  );
}

export default MapLegend;
