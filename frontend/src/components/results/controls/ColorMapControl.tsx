/**
 * ColorMapControl - standalone control to choose a colormap
 */
import {
  FormControl,
  InputLabel,
  MenuItem,
  Select,
  type SelectChangeEvent,
} from '@mui/material';
import { COLORMAPS, type ColormapName } from '../../common/colormaps';

export interface ColorMapControlProps {
  value: ColormapName;
  onChange: (value: ColormapName) => void;
  disabled?: boolean;
  size?: 'small' | 'medium';
  fullWidth?: boolean;
  label?: string;
  id?: string;
}

export function ColorMapControl({
  value,
  onChange,
  disabled = false,
  size = 'small',
  fullWidth = true,
  label = 'Colormap',
  id = 'colormap-select',
}: ColorMapControlProps) {
  const labelId = `${id}-label`;

  const handleChange = (e: SelectChangeEvent) => {
    onChange(e.target.value as ColormapName);
  };

  return (
    <FormControl size={size} fullWidth={fullWidth} disabled={disabled}>
      <InputLabel id={labelId}>{label}</InputLabel>
      <Select
        labelId={labelId}
        id={id}
        value={value}
        label={label}
        onChange={handleChange}
      >
        {Object.entries(COLORMAPS).map(([key, colormap]) => (
          <MenuItem key={key} value={key}>
            {colormap.name}
          </MenuItem>
        ))}
      </Select>
    </FormControl>
  );
}

export default ColorMapControl;
