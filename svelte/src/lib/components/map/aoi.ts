// Shared AOI (Area of Interest) depiction — the SINGLE source of truth for how a
// project's region is drawn on EVERY map (the Explore map and the region-editor
// preview): the real analysis boundary as a SOLID sky-blue line, and the
// `region.buffer_m` acquisition halo (when present) as a DASHED lighter line of
// the same hue. Both the declarative <AoiLayer> (svelte-maplibre-gl) and the raw
// MapLibre MapPreview build their region/buffer paint from here, so the two maps
// stay pixel-consistent. Pure module (no Svelte runtime) — unit-testable.
import type { ExpressionSpecification, LineLayerSpecification } from 'maplibre-gl';
import { STROKE_SHAPE, linePaint, zoomWidth } from '$lib/components/explore/paint';
import { featureCollectionBounds, type LngLatBBox } from './bounds';

/** Canonical AOI hue (sky-500) — the region colour across the whole app. */
export const AOI_COLOR = '#0ea5e9';

const REGION_WIDTH = 2; // px at the reference zoom (the prominent boundary)
const BUFFER_WIDTH = 1.5; // px — the halo reads as secondary
const BUFFER_OPACITY = 0.55;
const BUFFER_DASH: [number, number] = [2, 2];

/** Property the buffered region feature carries (RegionLoader stamps
 *  `attributes_json.buffered_from` on the acquisition halo; the real boundary
 *  lacks it). The AOI layer splits the two features of the `region` GeoJSON
 *  collection by its presence. */
export const BUFFER_PROP = 'buffered_from';

/** Keep ONLY the real analysis boundary (no `buffered_from`). */
export const AOI_REGION_FILTER = ['!', ['has', BUFFER_PROP]] as ExpressionSpecification;
/** Keep ONLY the buffer halo (`buffered_from` present). */
export const AOI_BUFFER_FILTER = ['has', BUFFER_PROP] as ExpressionSpecification;

/** The AOI's framing bounds, derived from the SAME `region` GeoJSON that draws it
 *  and filtered by the SAME buffered/unbuffered rule (`BUFFER_PROP`) — so a map
 *  always frames exactly what it depicts. `includeBuffer` mirrors
 *  `<AoiLayer showBuffer>`: Explore frames the buffered footprint (it draws the
 *  halo); Results frames the real boundary only. Returns null when the region
 *  geometry isn't loaded yet. */
export function aoiBounds(
	fc: GeoJSON.FeatureCollection | null | undefined,
	includeBuffer: boolean
): LngLatBBox | null {
	if (!fc) return null;
	const features = includeBuffer
		? fc.features
		: fc.features.filter((f) => !(f.properties as Record<string, unknown> | null)?.[BUFFER_PROP]);
	return featureCollectionBounds({ type: 'FeatureCollection', features });
}

type LinePaint = NonNullable<LineLayerSpecification['paint']>;

/** Solid boundary line paint. Reuses the shared `linePaint` so the boundary
 *  hover-highlights and zoom-scales exactly like every other Explore line. */
export function aoiRegionLinePaint(zoomScaling = true): LinePaint {
	return linePaint({ color: AOI_COLOR, size: REGION_WIDTH, opacity: 1 }, zoomScaling) as LinePaint;
}

/** Dashed buffer line paint — same hue, lighter, non-interactive (no hover). */
export function aoiBufferLinePaint(zoomScaling = true): LinePaint {
	return {
		'line-color': AOI_COLOR,
		'line-width': zoomWidth(STROKE_SHAPE, BUFFER_WIDTH, zoomScaling),
		'line-opacity': BUFFER_OPACITY,
		'line-dasharray': BUFFER_DASH
	};
}

/** Faint boundary fill — for the region-editor preview's filled look. The Explore
 *  map draws outlines only (a filled region would obscure the layers under it). */
export const AOI_FILL_OPACITY = 0.12;
export function aoiRegionFillPaint() {
	return { 'fill-color': AOI_COLOR, 'fill-opacity': AOI_FILL_OPACITY };
}
