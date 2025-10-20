import { toGeoJsonFeature, type ProcessedPlace } from '@/services/geocoding';
import { LoadingSpinner } from '../../common/loading';
import PlaceNameInput from '../../common/region/PlaceNameInput';
import RegionPreviewMap from '../../common/region/RegionPreviewMap';

interface PlaceNameModeProps {
  placeQuery: string;
  placeResult: ProcessedPlace | null;
  placeOptions: ProcessedPlace[];
  searchLoading: boolean;
  detailsLoading: boolean;
  onQueryChange: (query: string) => void;
  onPlaceSelect: (place: ProcessedPlace | null) => void;
}

export default function PlaceNameMode({
  placeQuery,
  placeResult,
  placeOptions,
  searchLoading,
  detailsLoading,
  onQueryChange,
  onPlaceSelect,
}: PlaceNameModeProps) {
  return (
    <>
      <PlaceNameInput
        value={placeResult}
        inputValue={placeQuery ?? ''}
        onInputChange={onQueryChange}
        options={placeOptions}
        loading={searchLoading || detailsLoading}
        onChange={onPlaceSelect}
        textFieldSize="small"
      />

      {detailsLoading && <LoadingSpinner message="Loading place details..." />}

      {placeResult && placeResult.feature && !detailsLoading && (
        <RegionPreviewMap
          key={placeResult.osmId}
          height={280}
          geometry={toGeoJsonFeature(placeResult)}
          bboxGeometry={null}
        />
      )}
    </>
  );
}
