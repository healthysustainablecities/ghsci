import { Box } from '@mui/material';
import Colorbar, { type ColorbarProps } from './Colorbar';
import CategoricalLegend, { type CategoricalLegendProps } from './CategoricalLegend';

export type LegendMode = 'continuous' | 'categorical';

export interface LegendProps {
  mode: LegendMode;
  continuous?: ColorbarProps;
  categorical?: CategoricalLegendProps;
  // Overlay style (e.g., to place atop a map)
  elevation?: number;
  border?: boolean;
  radius?: number;
}

export default function Legend({ mode, continuous, categorical, elevation = 0, border = false, radius = 0.75 }: LegendProps) {
  return (
    <Box sx={{ p: 0.5, bgcolor: (t) => t.palette.background.paper, border: border ? '1px solid rgba(0,0,0,0.12)' : 'none', borderRadius: radius, boxShadow: elevation ? (elevation as any) : 'none', opacity: 0.8 }}>
      {mode === 'continuous' && continuous && (
        <Colorbar {...continuous} />
      )}
      {mode === 'categorical' && categorical && (
        <CategoricalLegend {...categorical} />
      )}
    </Box>
  );
}
