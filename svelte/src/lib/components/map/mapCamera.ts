import type { FitBoundsOptions, Map as MlMap } from 'maplibre-gl';
import type { LngLatBBox } from './bounds';

export type MapBbox = LngLatBBox;

export const DEFAULT_FIT_OPTIONS: FitBoundsOptions = {
	padding: 40,
	maxZoom: 14,
	animate: false
};

export function isValidBbox(bbox: MapBbox | null | undefined): bbox is MapBbox {
	if (!bbox) return false;
	const [minLng, minLat, maxLng, maxLat] = bbox;
	return (
		Number.isFinite(minLng) &&
		Number.isFinite(minLat) &&
		Number.isFinite(maxLng) &&
		Number.isFinite(maxLat) &&
		minLng < maxLng &&
		minLat < maxLat
	);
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
		{ ...DEFAULT_FIT_OPTIONS, ...options }
	);
	return true;
}
