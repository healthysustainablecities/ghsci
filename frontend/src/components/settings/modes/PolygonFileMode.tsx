import { Alert } from '@mui/material';
import { useGetGeojsonApiV1VectorsGeojsonGet, useValidateVectorApiV1VectorsValidateGet } from '../../../generated/api';
import { formatFileError } from '../../../utils/apiErrorMessages';
import FileUploadInput from '../../common/FileUploadInput';
import { LoadingSpinner } from '../../common/loading';
import RegionPreviewMap from '../../common/region/RegionPreviewMap';

interface PolygonFileModeProps {
  polygonPath: string;
  activeProject: string;
  onPathChange: (path: string) => void;
}

export default function PolygonFileMode({
  polygonPath,
  activeProject,
  onPathChange,
}: PolygonFileModeProps) {
  // Validate polygon file when selected
  const shouldValidatePolygon = !!polygonPath?.trim();
  const { data: validateData, isLoading: polygonLoading, error: polygonErr } = useValidateVectorApiV1VectorsValidateGet(
    { path: polygonPath || '', expect: 'polygon' },
    { query: { enabled: shouldValidatePolygon, retry: false } }
  );
  const polygonMeta: any = validateData as any;
  const polygonErrorMessage = polygonErr ? formatFileError(polygonErr as any, 'polygon') : null;

  // Fetch polygon geometry only after successful validation
  const shouldFetchPolygonGeojson = !!polygonPath && !!polygonMeta?.ok && !polygonLoading && !polygonErrorMessage;
  const { data: polygonGeojson, isLoading: polygonGeojsonLoading, error: polygonGeojsonErr } = useGetGeojsonApiV1VectorsGeojsonGet(
    { path: polygonPath || '' },
    { query: { enabled: shouldFetchPolygonGeojson, retry: false } }
  );
  const polygonGeojsonErrorMessage = polygonGeojsonErr ? formatFileError(polygonGeojsonErr as any, 'polygon') : null;

  return (
    <>
      <FileUploadInput
        value={polygonPath}
        onChange={onPathChange}
        kind="region"
        accept=".geojson,.gpkg,.parquet,.json"
        allowedExtensions={['.geojson', '.gpkg', '.parquet', '.json']}
        label="Region Boundary File"
        projectName={activeProject || ''}
        helperText="Choose a vector file for the analysis region boundary"
      />

      {polygonLoading && <LoadingSpinner message="Loading polygon file..." />}

      {polygonErrorMessage && (
        <Alert severity="error" sx={{ mt: 1 }}>
          {polygonErrorMessage}
        </Alert>
      )}

      {polygonMeta && polygonMeta.ok && !polygonLoading && !polygonErrorMessage && (
        <>
          {polygonGeojsonLoading && <LoadingSpinner message="Loading geometry..." />}

          {polygonGeojsonErrorMessage && (
            <Alert severity="error" sx={{ mt: 1 }}>
              {polygonGeojsonErrorMessage}
            </Alert>
          )}

          {polygonGeojson && !polygonGeojsonLoading && !polygonGeojsonErrorMessage && (
            <RegionPreviewMap
              height={280}
              geometry={polygonGeojson as any}
              bboxGeometry={null}
            />
          )}
        </>
      )}
    </>
  );
}
