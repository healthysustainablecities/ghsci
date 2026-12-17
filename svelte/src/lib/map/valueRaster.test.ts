import {
	createExpression,
	latest,
	type StylePropertySpecification
} from '@maplibre/maplibre-gl-style-spec';
import proj4 from 'proj4';
import { describe, expect, it } from 'vitest';

import type { ChoroplethScale } from '#lib/choropleth/index.js';

import {
	cellAt,
	classRunStops,
	codeOf,
	thresholdStops,
	tilePixel,
	type RasterTileJson,
	valueOf
} from './valueRaster';

const TOP = 2 ** 24 - 1;
const CLEAR = 'rgba(0,0,0,0)';

function tileJson(vmin: number, vmax: number, extra: Partial<RasterTileJson> = {}): RasterTileJson {
	return {
		vmin,
		step: vmax > vmin ? (vmax - vmin) / (TOP - 1) : 1,
		rule: 'mean',
		crs: '+proj=longlat +datum=WGS84 +no_defs',
		transform: [0.01, 0, 10, 0, -0.01, 50],
		width: 100,
		height: 100,
		bounds: [10, 49, 11, 50],
		exact_zoom: 10,
		minzoom: 0,
		maxzoom: 12,
		percentiles: [],
		tilejson: '3.0.0',
		tiles: ['/api/v1/projects/p/rasters/k/{z}/{x}/{y}.png'],
		tileSize: 256,
		...extra
	};
}

const scale = (breaks: number[], colors: string[]): ChoroplethScale => ({
	breaks,
	colors,
	min: 0,
	max: 0
});

/** Evaluate the colour expression at an integer code, as `color-relief` does. */
function colourAt(expr: unknown, code: number): string {
	const parsed = createExpression(
		expr,
		'layers[0].paint.color-relief-color',
		latest['paint_color-relief']['color-relief-color'] as StylePropertySpecification
	);
	if (parsed.result !== 'success') throw new Error(JSON.stringify(parsed.value));
	const c = parsed.value.evaluate({ zoom: 0, elevation: code } as never) as {
		r: number;
		g: number;
		b: number;
		a: number;
	};
	return `rgba(${Math.round(c.r * 255)},${Math.round(c.g * 255)},${Math.round(c.b * 255)},${c.a})`;
}

function stopsOf(expr: unknown[]): number[] {
	return expr.slice(3).filter((_, i) => i % 2 === 0) as number[];
}

const RED = 'rgba(255,0,0,1)';
const GREEN = 'rgba(0,255,0,1)';
const BLUE = 'rgba(0,0,255,1)';

describe('codes', () => {
	it('valueOf(codeOf(v)) is within step / 2', () => {
		const tj = tileJson(-3.5, 1234.25);
		for (const v of [-3.5, 0, 1, 17.123, 999.9, 1234.25]) {
			expect(Math.abs((valueOf(codeOf(v, tj), tj) as number) - v)).toBeLessThanOrEqual(
				tj.step / 2 + 1e-9
			);
		}
		expect(codeOf(-3.5, tj)).toBe(1);
		expect(codeOf(1234.25, tj)).toBe(TOP);
		expect(valueOf(0, tj)).toBeNull();
	});

	// The same cases as the server's `test_value_raster.py`: a break and the cells
	// that hold its value must share a code, or those cells fall one class low.
	it.each([
		[4, 3, 12582912],
		[4, 1, 4194305],
		[10, 0.1, 167773],
		[1, 0.803, 13472103]
	])('in 0..%d, %d has the code the server sends', (top, value, code) => {
		expect(codeOf(value, tileJson(0, top))).toBe(code);
	});

	it('a float64 break has the code of the float32 the raster stores', () => {
		const stored = Math.fround(20.74343451);
		const tj = tileJson(stored, stored + 2 ** -19);
		expect(codeOf(20.74343451, tj)).toBe(codeOf(stored, tj));
	});
});

describe('classRunStops', () => {
	it('a value equal to a break gets the upper class', () => {
		const tj = tileJson(0, 100);
		const expr = classRunStops(scale([50], [RED, GREEN]), tj);
		expect(colourAt(expr, codeOf(50, tj))).toBe(GREEN);
		expect(colourAt(expr, codeOf(50, tj) - 1)).toBe(RED);
		expect(colourAt(expr, 1)).toBe(RED);
		expect(colourAt(expr, TOP)).toBe(GREEN);
		expect(colourAt(expr, 0)).toBe(CLEAR);
	});

	it('a fixed scale whose breaks all fall outside the data renders one class', () => {
		const tj = tileJson(10, 20);
		const expr = classRunStops(scale([100, 200], [RED, GREEN, BLUE]), tj);
		expect(colourAt(expr, 1)).toBe(RED);
		expect(colourAt(expr, TOP)).toBe(RED);
		expect(colourAt(expr, 0)).toBe(CLEAR);
	});

	it('a constant layer renders one class', () => {
		const tj = tileJson(7, 7);
		expect(tj.step).toBe(1);
		const expr = classRunStops(scale([], [BLUE]), tj);
		expect(colourAt(expr, codeOf(7, tj))).toBe(BLUE);
		expect(colourAt(expr, 0)).toBe(CLEAR);
	});

	it('a break below vmin leaves every code in the upper class', () => {
		const tj = tileJson(10, 20);
		const expr = classRunStops(scale([5, 15], [RED, GREEN, BLUE]), tj);
		expect(colourAt(expr, 1)).toBe(GREEN);
		expect(colourAt(expr, codeOf(15, tj))).toBe(BLUE);
		expect(colourAt(expr, 0)).toBe(CLEAR);
	});

	it('values below transparentBelow are transparent', () => {
		const tj = tileJson(0, 10);
		const expr = classRunStops(scale([5], [RED, GREEN]), tj, 1);
		expect(colourAt(expr, 1)).toBe(CLEAR);
		expect(colourAt(expr, codeOf(1, tj) - 1)).toBe(CLEAR);
		expect(colourAt(expr, codeOf(1, tj))).toBe(RED);
		expect(colourAt(expr, codeOf(5, tj))).toBe(GREEN);
	});

	it('stops are strictly ascending for 1-9 classes', () => {
		const tj = tileJson(0, 1);
		for (let n = 1; n <= 9; n += 1) {
			const breaks = Array.from({ length: n - 1 }, (_, i) => (i + 1) / n);
			const colors = Array.from({ length: n }, (_, i) => `rgba(${i},0,0,1)`);
			const expr = classRunStops(scale(breaks, colors), tj) as unknown[];
			const stops = stopsOf(expr);
			stops.slice(1).forEach((s, i) => expect(s).toBeGreaterThan(stops[i]));
			expect(stops[0]).toBe(0);
			expect(stops.at(-1)).toBe(TOP);
			expect(() => colourAt(expr, 1)).not.toThrow();
		}
	});
});

describe('cellAt', () => {
	const lattices: [string, string, number[]][] = [
		[
			'UTM',
			'+proj=utm +zone=28 +datum=WGS84 +units=m +no_defs',
			[100, 0, 450000, 0, -100, 3110000]
		],
		[
			'Mollweide',
			'+proj=moll +lon_0=0 +x_0=0 +y_0=0 +datum=WGS84 +units=m +no_defs',
			[100, 0, -1500000, 0, -100, 3500000]
		],
		['EPSG:4326', '+proj=longlat +datum=WGS84 +no_defs', [0.001, 0, -15.5, 0, -0.001, 28.2]]
	];

	for (const [name, crs, transform] of lattices) {
		it(`round-trips cell centres for a ${name} lattice`, () => {
			const tj = tileJson(0, 1, { crs, transform, width: 50, height: 40 });
			const [a, , c, , e, f] = transform;
			for (const [row, col] of [
				[0, 0],
				[39, 49],
				[17, 23]
			]) {
				const centre = proj4(crs, 'WGS84', [c + (col + 0.5) * a, f + (row + 0.5) * e]) as [
					number,
					number
				];
				const cell = cellAt(centre, tj);
				expect(cell).not.toBeNull();
				expect(cell?.row).toBe(row);
				expect(cell?.col).toBe(col);
				expect(cell?.ring).toHaveLength(5);
				expect(cell?.ring[0]).toEqual(cell?.ring[4]);
				// the corners bracket the place they were found from
				const lngs = cell!.ring.map(([lng]) => lng);
				const lats = cell!.ring.map(([, lat]) => lat);
				expect(Math.min(...lngs)).toBeLessThan(centre[0]);
				expect(Math.max(...lngs)).toBeGreaterThan(centre[0]);
				expect(Math.min(...lats)).toBeLessThan(centre[1]);
				expect(Math.max(...lats)).toBeGreaterThan(centre[1]);
				expect(cell?.centre[0]).toBeCloseTo(centre[0], 9);
				expect(cell?.centre[1]).toBeCloseTo(centre[1], 9);
			}
			const outside = proj4(crs, 'WGS84', [c - a, f]) as [number, number];
			expect(cellAt(outside, tj)).toBeNull();
		});
	}

	it('a place the projection cannot map is off the lattice, not a NaN cell', () => {
		// A LAEA lattice (Europe) has no image of the far side of the globe: NaN.
		const crs =
			'+proj=laea +lat_0=52 +lon_0=10 +x_0=4321000 +y_0=3210000 +ellps=GRS80 +units=m +no_defs';
		const tj = tileJson(0, 1, { crs, transform: [100, 0, 4000000, 0, -100, 3300000] });
		expect(cellAt([-170, -52], tj)).toBeNull();
	});
});

describe('tilePixel', () => {
	it('finds the tile and pixel of a place', () => {
		expect(tilePixel([0, 0], 0, 256)).toEqual({ x: 0, y: 0, px: 128, py: 128 });
		expect(tilePixel([-180, 85.05], 1, 256)).toEqual({ x: 0, y: 0, px: 0, py: 0 });
		// Las Palmas at z12: x 1872.6298, y 1714.3355 (slippy-map numbering).
		expect(tilePixel([-15.4134, 28.1235], 12, 256)).toEqual({ x: 1872, y: 1714, px: 161, py: 85 });
	});

	it("counts the pixel in the TileJSON's tile size", () => {
		expect(tilePixel([0, 0], 0, 512)).toEqual({ x: 0, y: 0, px: 256, py: 256 });
	});
});

describe('thresholdStops', () => {
	it('splits at code(T): within T (d <= T) one colour, beyond it the other', () => {
		const tj = tileJson(0, 1500);
		const expr = thresholdStops(500, tj, [RED, BLUE]);
		expect(colourAt(expr, 1)).toBe(RED);
		expect(colourAt(expr, codeOf(500, tj))).toBe(RED);
		expect(colourAt(expr, codeOf(500, tj) + 1)).toBe(BLUE);
		expect(colourAt(expr, TOP)).toBe(BLUE);
		expect(colourAt(expr, 0)).toBe(CLEAR);
	});

	it('a threshold outside the data paints one run', () => {
		const tj = tileJson(100, 200);
		const below = thresholdStops(50, tj, [RED, BLUE]);
		expect(colourAt(below, 1)).toBe(BLUE);
		expect(colourAt(below, TOP)).toBe(BLUE);
		const above = thresholdStops(5000, tj, [RED, BLUE]);
		expect(colourAt(above, 1)).toBe(RED);
		expect(colourAt(above, TOP)).toBe(RED);
		expect(colourAt(above, 0)).toBe(CLEAR);
	});
});
