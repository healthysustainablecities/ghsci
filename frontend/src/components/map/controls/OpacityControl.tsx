/**
 * OpacityControl - standalone control to adjust layer opacity
 */
import { Slider, Stack, Typography } from '@mui/material';

export interface OpacityControlProps {
  value: number; // 0..1
  onChange: (value: number) => void;
  disabled?: boolean;
  step?: number;
  size?: 'small' | 'medium';
  label?: string;
  maxWidth?: number;
}

export function OpacityControl({
  value,
  onChange,
  disabled = false,
  step = 0.1,
  size = 'small',
  label = 'Opacity',
  maxWidth = 300,
}: OpacityControlProps) {
  return (
    <Stack direction="row" spacing={1} alignItems="center">
      <Typography
        variant="body2"
        color="text.secondary"
        sx={{ minWidth: 'fit-content' }}
      >
        {label}
      </Typography>
      <Slider
        disabled={disabled}
        value={value}
        onChange={(_, v) => onChange(v as number)}
        step={step}
        min={0}
        max={1}
        valueLabelDisplay="auto"
        size={size}
        aria-label="Layer opacity"
        sx={{ maxWidth }}
      />
    </Stack>
  );
}

export default OpacityControl;
