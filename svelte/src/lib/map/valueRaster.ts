// Value rasters (ADR 0027): the API serves a lattice as 24-bit integer codes in
// RGB tiles; MapLibre decodes them with `raster-dem` and colours them with
// `color-relief`, whose `['elevation']` is the code. These pure helpers turn a
// `ChoroplethScale` into class-run stops over codes and project a pointer into the
// lattice for hover.
import type { ExpressionSpecification } from 'maplibre-gl';
import proj4, { type Converter } from 'proj4';

import type { components } from '#lib/api/schema.js';
import type { ChoroplethScale } from '#lib/choropleth/index.js';

export type RasterTileJson = components['schemas']['RasterTileJson'];

/** The highest code a tile can carry; code 0 is no data. */
const TOP_CODE = 2 ** 24 - 1;
const CLEAR = 'rgba(0,0,0,0)';

/** The code the server gives `value` (`encode_codes`): of its float32, a half up. */
export const codeOf = (value: number, tj: RasterTileJson): number =>
	Math.floor((Math.fround(value) - tj.vmin) / tj.step + 0.5) + 1;

export const valueOf = (code: number, tj: RasterTileJson): number | null =>
	code === 0 ? null : tj.vmin + (code - 1) * tj.step;

/** A `color-relief` colour over codes: each class is a constant run over
 *  `[codeOf(lower), codeOf(upper) - 1]` (a value equal to a break takes the upper
 *  class, as the vector `step` does), clipped to `[1, TOP_CODE]`. Code 0 and codes
 *  of values below `transparentBelow` are transparent. Every run emits its first
 *  and last code, so stops are strictly ascending and there is always one. */
export function classRunStops(
	scale: ChoroplethScale,
	tj: RasterTileJson,
	transparentBelow?: number | null
): ExpressionSpecification {
	const floor = transparentBelow == null ? 1 : Math.max(1, codeOf(transparentBelow, tj));
	const runs: [number, number, string][] = [[0, Math.min(floor - 1, TOP_CODE), CLEAR]];
	scale.colors.forEach((colour, k) => {
		const lo = k === 0 ? floor : Math.max(floor, codeOf(scale.breaks[k - 1], tj));
		const hi =
			k === scale.breaks.length ? TOP_CODE : Math.min(TOP_CODE, codeOf(scale.breaks[k], tj) - 1);
		if (lo <= hi) runs.push([lo, hi, colour]);
	});
	return relief(runs);
}

/** A distance read at a threshold `thresholdM`: codes up to `codeOf(T)` (within T,
 *  as the binary score's `d <= T`) take `within`, the rest `beyond`; code 0 is
 *  transparent. A paint change, never a request. */
export function thresholdStops(
	thresholdM: number,
	tj: RasterTileJson,
	[within, beyond]: [string, string]
): ExpressionSpecification {
	const split = Math.min(TOP_CODE, Math.max(0, codeOf(thresholdM, tj)));
	const runs: [number, number, string][] = [[0, 0, CLEAR]];
	if (split >= 1) runs.push([1, split, within]);
	if (split < TOP_CODE) runs.push([split + 1, TOP_CODE, beyond]);
	return relief(runs);
}

/** Constant colour runs `[lo, hi, colour]` over ascending codes, as stops. */
function relief(runs: [number, number, string][]): ExpressionSpecification {
	const stops = runs.flatMap(([lo, hi, colour]) =>
		hi > lo ? [lo, colour, hi, colour] : [lo, colour]
	);
	return ['interpolate', ['linear'], ['elevation'], ...stops] as ExpressionSpecification;
}

// One converter per lattice CRS: a hover reads a cell per pointer move.
const converters = new Map<string, Converter>();
const latticeOf = (crs: string): Converter => {
	let converter = converters.get(crs);
	if (!converter) converters.set(crs, (converter = proj4('WGS84', crs)));
	return converter;
};

/** The lattice cell under `lngLat`, with its outline as a closed lng/lat ring and
 *  its centre, or `null` outside the lattice. */
export function cellAt(
	lngLat: [number, number],
	tj: RasterTileJson
): { row: number; col: number; ring: [number, number][]; centre: [number, number] } | null {
	const toLattice = latticeOf(tj.crs);
	const [a, b, c, d, e, f] = tj.transform;
	const [x, y] = toLattice.forward(lngLat);
	const det = a * e - b * d;
	const col = Math.floor((e * (x - c) - b * (y - f)) / det);
	const row = Math.floor((a * (y - f) - d * (x - c)) / det);
	// Written so NaN (a place the projection cannot map) fails it too.
	if (!(col >= 0 && col < tj.width && row >= 0 && row < tj.height)) return null;
	const corner = (i: number, j: number): [number, number] =>
		toLattice.inverse([a * i + b * j + c, d * i + e * j + f]);
	const ring = [
		corner(col, row),
		corner(col + 1, row),
		corner(col + 1, row + 1),
		corner(col, row + 1),
		corner(col, row)
	];
	return { row, col, ring, centre: corner(col + 0.5, row + 0.5) };
}

/** The Web Mercator tile at zoom `z` under `lngLat`, and the pixel in it, for tiles
 *  `tileSize` px wide (the TileJSON's). */
export function tilePixel(
	[lng, lat]: [number, number],
	z: number,
	tileSize: number
): { x: number; y: number; px: number; py: number } {
	const n = 2 ** z;
	const sin = Math.sin((lat * Math.PI) / 180);
	const fx = ((lng + 180) / 360) * n;
	const fy = (0.5 - Math.log((1 + sin) / (1 - sin)) / (4 * Math.PI)) * n;
	const x = Math.floor(fx);
	const y = Math.floor(fy);
	return { x, y, px: Math.floor((fx - x) * tileSize), py: Math.floor((fy - y) * tileSize) };
}
