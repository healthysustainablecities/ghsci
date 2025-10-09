import BoundsEditor from '../../common/region/BoundsEditor';
import RegionPreviewMap from '../../common/region/RegionPreviewMap';

type Bounds = [number, number, number, number];

interface BoundsModeProps {
  bounds: Bounds | undefined;
  bboxDraft: Array<number | undefined>;
  crs: string;
  onBboxChange: (idx: number, value: string) => void;
  onCrsChange: (value: string) => void;
}

export default function BoundsMode({
  bounds,
  bboxDraft,
  crs,
  onBboxChange,
  onCrsChange,
}: BoundsModeProps) {
  return (
    <>
      <BoundsEditor
        bboxDraft={bboxDraft}
        onBboxChange={onBboxChange}
        crsCode={crs.replace(/^EPSG:/i, '')}
        onCrsChange={onCrsChange}
        textFieldSize="small"
      />

      <RegionPreviewMap
        height={280}
        geometry={null}
        bboxGeometry={
          Array.isArray(bounds) && bounds.length === 4
            ? {
                type: 'FeatureCollection',
                features: [
                  {
                    type: 'Feature',
                    geometry: {
                      type: 'Polygon',
                      coordinates: [
                        [
                          [bounds[0], bounds[1]],
                          [bounds[2], bounds[1]],
                          [bounds[2], bounds[3]],
                          [bounds[0], bounds[3]],
                          [bounds[0], bounds[1]],
                        ],
                      ],
                    },
                    properties: {},
                  },
                ],
              }
            : null
        }
      />
    </>
  );
}
