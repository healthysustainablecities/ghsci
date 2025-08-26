import { Box, Typography } from '@mui/material';
import { cssLinearGradientFromStops, getColormap } from './colormaps';
import type { ColormapName } from './colormaps';

export interface ColorbarProps {
  colormap: ColormapName;
  min: number;
  max: number;
  title?: string;
  // Optional tick count or explicit ticks
  ticks?: number | number[];
  // Orientation and size
  orientation?: 'horizontal' | 'vertical';
  barThickness?: number;
  // Renders compact UI with tight fonts and margins
  dense?: boolean;
  units?: string; // optional units suffix on max label
}

function generateTicks(min: number, max: number, ticks?: number | number[]): number[] {
  if (Array.isArray(ticks)) return ticks;
  const count = typeof ticks === 'number' && ticks > 1 ? Math.min(Math.max(Math.floor(ticks), 2), 10) : 5;
  const step = (max - min) / (count - 1);
  return Array.from({ length: count }, (_, i) => min + i * step);
}

function formatTick(value: number): string {
  const abs = Math.abs(value);
  if (abs >= 1000 || abs === 0) return value.toFixed(0);
  if (abs < 1) return value.toPrecision(2);
  return value.toFixed(2);
}

export function Colorbar(props: ColorbarProps) {
  const { colormap, min, max, title, ticks, orientation = 'horizontal', barThickness = 12, dense = true, units } = props;
  const map = getColormap(colormap);
  const gradient = cssLinearGradientFromStops(map.stops, orientation === 'horizontal' ? 'to right' : 'to top');
  const tickValues = generateTicks(min, max, ticks);

  const spacing = dense ? 0.5 : 1;
  const fontSize = dense ? 11 : 12;
  const barLength = orientation === 'horizontal' ? '100%' : 160;

  return (
    <Box sx={{ display: 'flex', flexDirection: orientation === 'horizontal' ? 'column' : 'row', gap: 1.0 }}>
      {title && (
        <Typography variant="caption" sx={{ fontSize, opacity: 0.9 }}>{title}</Typography>
      )}
      <Box sx={{ display: 'flex', flexDirection: orientation === 'horizontal' ? 'column' : 'row', alignItems: 'center', gap: spacing }}>
        <Box
          sx={{
            width: orientation === 'horizontal' ? barLength : barThickness,
            height: orientation === 'horizontal' ? barThickness : barLength,
            backgroundImage: gradient,
            borderRadius: 0.75,
          }}
        />
        <Box sx={{ display: 'flex', flexDirection: orientation === 'horizontal' ? 'row' : 'column', justifyContent: 'space-between', width: orientation === 'horizontal' ? barLength : undefined, height: orientation === 'horizontal' ? undefined : barLength }}>
          {tickValues.map((v, i) => (
            <Typography key={i} variant="caption" sx={{ fontSize, color: 'text.secondary' }}>
              {`${formatTick(v)}${i === tickValues.length - 1 && units ? ` ${units}` : ''}`}
            </Typography>
          ))}
        </Box>
      </Box>
    </Box>
  );
}

export default Colorbar;
