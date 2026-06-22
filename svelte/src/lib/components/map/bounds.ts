// Compute the lng/lat bounding box of a GeoJSON FeatureCollection in a single
// pass over every coordinate. `aoiBounds` (map/aoi) uses this to frame a map to
// the region polygon it depicts (buffered or unbuffered). One coordinate pass
// over a region's rings — or ~41k sample points — is cheap (a few
// hundred-thousand comparisons, no allocation). Pure module — unit-tested
// directly (see bounds.test.ts).

import type * as GeoJSON from 'geojson';

/** [minLng, minLat, maxLng, maxLat]. */
export type LngLatBBox = [number, number, number, number];

export function featureCollectionBounds(
	fc: GeoJSON.FeatureCollection | undefined | null
): LngLatBBox | null {
	if (!fc || fc.features.length === 0) return null;

	let minLng = Infinity;
	let minLat = Infinity;
	let maxLng = -Infinity;
	let maxLat = -Infinity;

	const visit = (lng: number, lat: number): void => {
		if (!Number.isFinite(lng) || !Number.isFinite(lat)) return;
		if (lng < minLng) minLng = lng;
		if (lat < minLat) minLat = lat;
		if (lng > maxLng) maxLng = lng;
		if (lat > maxLat) maxLat = lat;
	};

	// Recursively walk arbitrarily-nested coordinate arrays (Point position,
	// Polygon rings, MultiPolygon parts) down to the leaf [lng, lat, ...].
	const walk = (coords: unknown): void => {
		if (!Array.isArray(coords)) return;
		if (typeof coords[0] === 'number' && typeof coords[1] === 'number') {
			visit(coords[0], coords[1]);
			return;
		}
		for (const c of coords) walk(c);
	};

	for (const f of fc.features) {
		const g = f.geometry;
		if (g && 'coordinates' in g) walk(g.coordinates);
	}

	return minLng === Infinity ? null : [minLng, minLat, maxLng, maxLat];
}
