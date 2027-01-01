import type { FitBoundsOptions, Map as MlMap } from 'maplibre-gl';
import type { LngLatBBox } from './bounds';

export type MapBbox = LngLatBBox;

/** How a map frames its content: px of padding around it, and the closest zoom.
 *  The e2e specs project a place to the page with these. */
export const MAP_FIT = { padding: 40, maxZoom: 14 } as const;

const DEFAULT_FIT_OPTIONS: FitBoundsOptions = { ...MAP_FIT, animate: false };

export function isValidBbox(bbox: MapBbox | null | undefined): bbox is MapBbox {
	if (!bbox) return false;
	const [minLng, minLat, maxLng, maxLat] = bbox;
	return bbox.every(Number.isFinite) && minLng < maxLng && minLat < maxLat;
}

export function bboxKey(bbox: MapBbox | null | undefined, scope = ''): string | null {
	if (!isValidBbox(bbox)) return null;
	const key = bbox.map((value) => Number(value).toFixed(6)).join(',');
	return scope ? `${scope}:${key}` : key;
}

export function fitMapToBbox(
	map: MlMap | undefined,
	bbox: MapBbox | null | undefined,
	options: FitBoundsOptions = DEFAULT_FIT_OPTIONS
): boolean {
	if (!map || !isValidBbox(bbox)) return false;
	map.fitBounds(
		[
			[bbox[0], bbox[1]],
			[bbox[2], bbox[3]]
		],
		// A fit turns the map north unless told its bearing: it keeps the view's.
		{ ...DEFAULT_FIT_OPTIONS, bearing: map.getBearing(), ...options }
	);
	return true;
}
