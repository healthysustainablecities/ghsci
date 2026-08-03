// Shared AOI (Area of Interest) depiction — the SINGLE source of truth for how a
// project's region is drawn on EVERY map (the Explore map and the region-editor
// preview): the real analysis boundary as a SOLID sky-blue line, and the
// `region.buffer_m` acquisition halo (when present) as a DASHED lighter line of
// the same hue. Both the declarative <AoiLayer> (svelte-maplibre-gl) and the raw
// MapLibre MapPreview build their region/buffer paint from here, so the two maps
// stay pixel-consistent. Pure module (no Svelte runtime) — unit-testable.
import type { ExpressionSpecification, LineLayerSpecification } from 'maplibre-gl';
import {
	STROKE_SHAPE,
	linePaint,
	zoomWidth,
	type ResolvedLayerStyle
} from '$lib/components/explore/paint';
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

/** The AOI defaults, as a style — identical to the `region` catalog entry, so a
 *  caller that resolves the layer's preference override lands here when there is
 *  none. */
const AOI_REGION_STYLE: ResolvedLayerStyle = {
	color: AOI_COLOR,
	size: REGION_WIDTH,
	opacity: 1
};

/** Solid boundary line paint. Reuses the shared `linePaint` so the boundary
 *  hover-highlights and zoom-scales exactly like every other Explore line.
 *
 *  `style` is the region's RESOLVED style (override → catalog). It is a parameter
 *  rather than a constant because the region is a layer like any other in the
 *  Preferences route and the layer panel's styling menu: both offer it a colour,
 *  width and opacity, and both wrote overrides that nothing read — the boundary
 *  was pinned to the constants below no matter what the user set. */
export function aoiRegionLinePaint(
	zoomScaling = true,
	style: ResolvedLayerStyle = AOI_REGION_STYLE
): LinePaint {
	return linePaint(style, zoomScaling) as LinePaint;
}

/** Dashed buffer line paint — same hue, lighter, non-interactive (no hover).
 *  Follows the region's COLOUR so the pair stays one depiction, but keeps its own
 *  width and opacity: the halo is deliberately secondary to the boundary, and
 *  making it track the boundary's width would erase that. */
export function aoiBufferLinePaint(
	zoomScaling = true,
	style: ResolvedLayerStyle = AOI_REGION_STYLE
): LinePaint {
	return {
		'line-color': style.color,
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
