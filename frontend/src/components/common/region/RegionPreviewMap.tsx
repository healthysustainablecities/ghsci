import MapContainer from '@/spatial/components/MapContainer';
import { Box } from '@mui/material';

interface RegionPreviewMapProps {
  geometry: any;
  bboxGeometry: any;
  height?: number;
}

export default function RegionPreviewMap({ geometry, bboxGeometry, height = 300 }: RegionPreviewMapProps) {
  return (
    <Box>
      <MapContainer interactions={{ scrollZoom: false }} height={height} geometry={geometry || bboxGeometry} />
    </Box>
  );
}
