import { Grid, InputAdornment, TextField } from '@mui/material';

interface BoundsEditorProps {
  bboxDraft: Array<number | undefined>;
  onBboxChange: (idx: number, value: string) => void;
  crsCode: string;
  onCrsChange: (value: string) => void;
  textFieldSize?: 'small' | 'medium';
}

const BOUNDS_FIELDS = [
  { key: 'minX', idx: 0, label: 'West (min lon)', min: -180, max: 180 },
  { key: 'minY', idx: 1, label: 'South (min lat)', min: -90, max: 90 },
  { key: 'maxX', idx: 2, label: 'East (max lon)', min: -180, max: 180 },
  { key: 'maxY', idx: 3, label: 'North (max lat)', min: -90, max: 90 },
] as const;

export default function BoundsEditor({ bboxDraft, onBboxChange, crsCode, onCrsChange, textFieldSize = 'small' }: BoundsEditorProps) {
  return (
    <Grid container spacing={2}>
      {BOUNDS_FIELDS.map((field) => {
        const value = bboxDraft[field.idx];
        const isNumber = typeof value === 'number' && Number.isFinite(value);

        return (
          <Grid size={{ xs: 12, sm: 6, md: 3, lg: 3 }} key={field.key}>
            <TextField
              required
              label={field.label}
              type="number"
              size={textFieldSize}
              variant="outlined"
              fullWidth
              value={isNumber ? value : ''}
              slotProps={{
                htmlInput: {
                  step: '0.0001',
                  min: field.min,
                  max: field.max,
                },
              }}
              onChange={(e) => onBboxChange(field.idx, e.target.value)}
            />
          </Grid>
        );
      })}

      <Grid size={{ xs: 12, sm: 6, md: 3, lg: 3 }}>
        <TextField
          required
          size={textFieldSize}
          variant="outlined"
          fullWidth
          label="CRS"
          value={crsCode}
          onChange={(e) => onCrsChange(e.target.value)}
          slotProps={{
            input: {
              startAdornment: (
                <InputAdornment position="start">EPSG:</InputAdornment>
              ),
            },
          }}
        />
      </Grid>
    </Grid>
  );
}
