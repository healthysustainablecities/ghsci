import type * as GeoJSON from 'geojson';

/** Twice a ring's signed planar area, in its own (degree) units: enough to rank the
 *  pieces of one area and areas against each other on a preview. */
function ringArea(ring: GeoJSON.Position[]): number {
	let sum = 0;
	for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
		sum += (ring[j][0] - ring[i][0]) * (ring[j][1] + ring[i][1]);
	}
	return Math.abs(sum) / 2;
}

function polygonArea(rings: GeoJSON.Position[][]): number {
	const [outer, ...holes] = rings;
	return outer ? ringArea(outer) - holes.reduce((sum, hole) => sum + ringArea(hole), 0) : 0;
}

/** One label anchor per area: the area's largest piece, so an area split in two is
 *  named once (MapLibre labels every piece of a MultiPolygon). `size` is that
 *  piece's area, for the labels' placement order. */
export function areaLabelFeatures(areas: GeoJSON.FeatureCollection): GeoJSON.FeatureCollection {
	const features: GeoJSON.Feature[] = [];
	for (const feature of areas.features) {
		const geometry = feature.geometry;
		const pieces =
			geometry?.type === 'Polygon'
				? [geometry.coordinates]
				: geometry?.type === 'MultiPolygon'
					? geometry.coordinates
					: [];
		let largest: GeoJSON.Position[][] | null = null;
		let size = -1;
		for (const piece of pieces) {
			const area = polygonArea(piece);
			if (area > size) [largest, size] = [piece, area];
		}
		if (largest) {
			features.push({
				type: 'Feature',
				geometry: { type: 'Polygon', coordinates: largest },
				properties: { name: feature.properties?.name ?? null, size }
			});
		}
	}
	return { type: 'FeatureCollection', features };
}
