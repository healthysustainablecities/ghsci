import CloudUploadIcon from '@mui/icons-material/CloudUpload';
import EditIcon from '@mui/icons-material/Edit';
import {
    Button,
    Dialog,
    DialogActions,
    DialogContent,
    DialogContentText,
    DialogTitle,
    Stack,
    TextField,
} from '@mui/material';
import type { Feature, MultiPolygon, Polygon } from 'geojson';
import { useCallback, useState } from 'react';

interface PolygonPreviewLoaderProps {
  onPolygonChange: (polygon: Feature<Polygon | MultiPolygon> | null, error: string | null) => void;
  buttonSize?: 'small' | 'medium' | 'large';
  spacing?: number;
}

export default function PolygonPreviewLoader({ onPolygonChange, buttonSize = 'medium', spacing = 3 }: PolygonPreviewLoaderProps) {
  const [textModalOpen, setTextModalOpen] = useState(false);
  const [geojsonText, setGeojsonText] = useState('');

  const handleFileUpload = useCallback(async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;

    try {
      const text = await file.text();
      const obj = JSON.parse(text);
      const feat: Feature<Polygon | MultiPolygon> = obj.type === 'Feature' ? obj : obj.features?.[0];

      if (!feat || (feat.geometry.type !== 'Polygon' && feat.geometry.type !== 'MultiPolygon')) {
        throw new Error('File must contain a Polygon or MultiPolygon feature');
      }

      onPolygonChange(feat, null);
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Invalid GeoJSON';
      onPolygonChange(null, message);
    }
  }, [onPolygonChange]);

  const handleTextModalSubmit = useCallback(() => {
    try {
      if (!geojsonText.trim()) {
        onPolygonChange(null, 'Please enter GeoJSON data');
        return;
      }

      const obj = JSON.parse(geojsonText);
      const feat: Feature<Polygon | MultiPolygon> = obj.type === 'Feature' ? obj : obj.features?.[0];

      if (!feat || (feat.geometry.type !== 'Polygon' && feat.geometry.type !== 'MultiPolygon')) {
        throw new Error('Must contain a Polygon or MultiPolygon feature');
      }

      onPolygonChange(feat, null);
      setTextModalOpen(false);
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Invalid GeoJSON';
      onPolygonChange(null, message);
    }
  }, [geojsonText, onPolygonChange]);

  return (
    <>
      <Stack direction="row" sx={{ flexWrap: 'wrap', gap: 2 }}>
        <Button
          variant="outlined"
          component="label"
          sx={{ minWidth: 200, flex: 1 }}
          startIcon={<CloudUploadIcon />}
          size={buttonSize}
        >
          Upload GeoJSON
          <input
            hidden
            type="file"
            accept=".json,.geojson,application/geo+json,application/json"
            onChange={handleFileUpload}
          />
        </Button>
        <Button
          variant="outlined"
          sx={{ minWidth: 200, flex: 1 }}
          startIcon={<EditIcon />}
          size={buttonSize}
          onClick={() => setTextModalOpen(true)}
        >
          Edit as Text
        </Button>
      </Stack>

      <Dialog
        open={textModalOpen}
        onClose={() => setTextModalOpen(false)}
        maxWidth="md"
        fullWidth
      >
        <DialogTitle>
          Edit GeoJSON
          <DialogContentText variant="body2" sx={{ mt: 1, fontWeight: 'normal' }}>
            Paste or edit your GeoJSON data. Must contain a valid Polygon or MultiPolygon feature.
          </DialogContentText>
        </DialogTitle>

        <DialogContent>
          <TextField
            multiline
            rows={12}
            fullWidth
            variant="outlined"
            size={buttonSize === 'small' ? 'small' : 'medium'}
            placeholder='{"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]}}'
            value={geojsonText}
            onChange={(e) => setGeojsonText(e.target.value)}
            slotProps={{
              input: {
                style: { fontFamily: 'monospace', fontSize: '14px' },
              },
            }}
          />
        </DialogContent>

        <DialogActions>
          <Button
            onClick={() => setTextModalOpen(false)}
            size={buttonSize}
            variant="outlined"
          >
            Cancel
          </Button>
          <Button
            onClick={handleTextModalSubmit}
            variant="contained"
            size={buttonSize}
          >
            Load Polygon
          </Button>
        </DialogActions>
      </Dialog>
    </>
  );
}
