// The rows of the results map's data table: the painted features on screen, one
// row per feature, with the value the map paints it with. Pure, so the table and
// its tests read the same thing.
import type * as GeoJSON from 'geojson';
import { hoverValue } from '#lib/components/layers/paint.js';

/** A queried map feature, narrowed to what a row needs (also what
 *  `maplibregl.MapGeoJSONFeature` provides). */
export interface ViewFeature {
	id?: string | number;
	properties?: Record<string, unknown> | null;
	geometry: GeoJSON.Geometry;
}

export interface ViewRow {
	id: string;
	value: number;
	/** The feature's people, or null where it has none to count. */
	population: number | null;
	/** The middle of the feature's extent on screen, `[lng, lat]`. */
	centre: [number, number];
}

/** The rows on screen at one moment, and whether they are overview areas. */
export interface ViewSnapshot {
	rows: ViewRow[];
	areas: boolean;
}

export type SortKey = 'value' | 'population';
export type SortDirection = 'ascending' | 'descending';

/** Every finite position of a geometry, as `[lng, lat]` pairs. */
function positions(geometry: GeoJSON.Geometry): GeoJSON.Position[] {
	switch (geometry.type) {
		case 'Point':
			return [geometry.coordinates];
		case 'MultiPoint':
		case 'LineString':
			return geometry.coordinates;
		case 'MultiLineString':
		case 'Polygon':
			return geometry.coordinates.flat();
		case 'MultiPolygon':
			return geometry.coordinates.flat(2);
		case 'GeometryCollection':
			return geometry.geometries.flatMap(positions);
	}
}

/** One row per painted feature. A feature a tile edge cuts comes back once per
 *  tile, with the same id: its parts are one row, centred on their joint extent.
 *  What the map does not paint (no value, or under the floor) is no row. `people`
 *  is false for overview areas, whose figure is a mean of their cells. */
export function viewRows(
	features: readonly ViewFeature[],
	attribute: string,
	{ hideBelow, people }: { hideBelow: number | null; people: boolean }
): ViewRow[] {
	const byId = new Map<string, { row: ViewRow; box: [number, number, number, number] }>();
	for (const [index, feature] of features.entries()) {
		const value = hoverValue(feature, attribute, { hideBelowValue: hideBelow });
		if (value === null) continue;
		const id = String(feature.id ?? feature.properties?.id ?? `#${index}`);
		const seen = byId.get(id);
		const box = seen?.box ?? [Infinity, Infinity, -Infinity, -Infinity];
		for (const [lng, lat] of positions(feature.geometry)) {
			box[0] = Math.min(box[0], lng);
			box[1] = Math.min(box[1], lat);
			box[2] = Math.max(box[2], lng);
			box[3] = Math.max(box[3], lat);
		}
		const raw = feature.properties?.population_total;
		const population = people && typeof raw === 'number' && Number.isFinite(raw) ? raw : null;
		byId.set(id, { row: seen?.row ?? { id, value, population, centre: [0, 0] }, box });
	}
	return [...byId.values()].map(({ row, box }) => ({
		...row,
		centre: [(box[0] + box[2]) / 2, (box[1] + box[3]) / 2]
	}));
}

/** The rows ordered by one column, either way; rows without a figure there last. */
export function sortRows(
	rows: readonly ViewRow[],
	key: SortKey,
	direction: SortDirection
): ViewRow[] {
	const sign = direction === 'ascending' ? 1 : -1;
	return [...rows].sort((a, b) => {
		const x = a[key];
		const y = b[key];
		if (x === null || y === null) return x === y ? 0 : x === null ? 1 : -1;
		return sign * (x - y);
	});
}
