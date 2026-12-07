// A raster layer as the map draws it: one band's values, sent whole by the server
// (`api/layer_raster.py`), classified and coloured here. Pure, so the picture, the
// legend and the value under the pointer are the same numbers.
import type { ChoroplethScale } from '#lib/choropleth/index.js';
import type { components } from '#lib/api/schema.js';

export type LayerRaster = components['schemas']['LayerRaster'];
export type ValueUnit = LayerRaster['unit'];

/** A decoded band: `data[row * width + column]`, rows from the north. */
export interface RasterGrid {
	width: number;
	height: number;
	/** West, south, east, north in degrees. */
	bounds: readonly [number, number, number, number];
	scale: number;
	nodata: number;
	unit: ValueUnit;
	data: Int16Array;
}

export function decodeRaster(
	raster: Omit<LayerRaster, 'bounds'> & { bounds: readonly number[] }
): RasterGrid {
	const bytes = Uint8Array.from(atob(raster.values), (c) => c.charCodeAt(0));
	// The server writes little-endian; so is every browser this app runs in.
	const data = new Int16Array(bytes.buffer, 0, raster.width * raster.height);
	return { ...raster, bounds: raster.bounds as RasterGrid['bounds'], data };
}

/** The band's values, for classifying: every one, or an even sample of at most
 *  about `limit` of them, always with the band's lowest and highest, so the
 *  legend's ends are the band's own and no pixel reads outside them. */
export function rasterValues(grid: RasterGrid, limit = 20_000): number[] {
	const step = Math.max(1, Math.ceil(grid.data.length / limit));
	const values: number[] = [];
	let low = Infinity;
	let high = -Infinity;
	for (let index = 0; index < grid.data.length; index += 1) {
		const raw = grid.data[index];
		if (raw === grid.nodata) continue;
		if (raw < low) low = raw;
		if (raw > high) high = raw;
		if (index % step === 0) values.push(raw / grid.scale);
	}
	if (step > 1 && high >= low) values.push(low / grid.scale, high / grid.scale);
	return values;
}

/** `#rgb`, `#rrggbb` or `rgb(r, g, b)`, the two spellings the palettes use. */
export function rgbOf(color: string): [number, number, number] {
	const hex = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(color.trim())?.[1];
	if (hex) {
		const full = hex.length === 3 ? [...hex].map((c) => c + c).join('') : hex;
		return [0, 2, 4].map((i) => parseInt(full.slice(i, i + 2), 16)) as [number, number, number];
	}
	const parts = /^rgba?\(([^)]+)\)$/i.exec(color.trim())?.[1].split(/[\s,/]+/);
	if (parts && parts.length >= 3) return parts.slice(0, 3).map(Number) as [number, number, number];
	throw new Error(`not a colour the map can paint: ${color}`);
}

/** The class a value falls in: its lower break is inclusive, as MapLibre's `step`
 *  paints the other choropleths. */
export function classOf(value: number, breaks: readonly number[]): number {
	let index = 0;
	while (index < breaks.length && value >= breaks[index]) index += 1;
	return index;
}

/** The band as RGBA pixels. A pixel with no value is left transparent: it is not
 *  the lowest class. */
export function paintRaster(grid: RasterGrid, scale: ChoroplethScale): Uint8ClampedArray {
	const colors = scale.colors.map(rgbOf);
	const pixels = new Uint8ClampedArray(grid.data.length * 4);
	for (let index = 0; index < grid.data.length; index += 1) {
		const raw = grid.data[index];
		if (raw === grid.nodata) continue;
		const color = colors[classOf(raw / grid.scale, scale.breaks)];
		const at = index * 4;
		pixels[at] = color[0];
		pixels[at + 1] = color[1];
		pixels[at + 2] = color[2];
		pixels[at + 3] = 255;
	}
	return pixels;
}

const mercatorY = (lat: number) => Math.log(Math.tan(Math.PI / 4 + (lat * Math.PI) / 360));

/** The value of the pixel at a place, or `null` outside the band or where it has
 *  none. Rows are even in the map's projection, not in degrees of latitude. */
export function valueAt(grid: RasterGrid, lng: number, lat: number): number | null {
	const [west, south, east, north] = grid.bounds;
	const x = (lng - west) / (east - west);
	const y = (mercatorY(north) - mercatorY(lat)) / (mercatorY(north) - mercatorY(south));
	if (!(x >= 0 && x < 1 && y >= 0 && y < 1)) return null;
	const raw = grid.data[Math.floor(y * grid.height) * grid.width + Math.floor(x * grid.width)];
	return raw === grid.nodata ? null : raw / grid.scale;
}

/** The four corners MapLibre's image source wants: from the north-west, clockwise. */
type Corner = [number, number];
export function cornersOf(grid: RasterGrid): [Corner, Corner, Corner, Corner] {
	const [west, south, east, north] = grid.bounds;
	return [
		[west, north],
		[east, north],
		[east, south],
		[west, south]
	];
}
