import { Tab, Tabs } from '@mui/material';

type Mode = 'place' | 'bbox' | 'polygon';

interface RegionTypeToggleProps {
  value: Mode;
  onChange: (value: Mode) => void;
}

export default function RegionTypeToggle({ value, onChange }: RegionTypeToggleProps) {
  return (
    <Tabs value={value} onChange={(_, v) => onChange(v)} variant="fullWidth">
      <Tab label="Place" value="place" />
      <Tab label="Bounds" value="bbox" />
      <Tab label="Polygon" value="polygon" />
    </Tabs>
  );
}
