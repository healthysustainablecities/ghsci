import { describe, expect, test } from 'vitest';
import {
	classOf,
	cornersOf,
	decodeRaster,
	paintRaster,
	rasterValues,
	rgbOf,
	valueAt,
	type LayerRaster
} from './raster';

/** 3 wide, 2 high, rows from the north; one pixel with no value. */
function raster(): LayerRaster {
	const data = new Int16Array([1000, 2500, -32768, 4000, 6000, 9000]);
	const bytes = new Uint8Array(data.buffer);
	return {
		width: 3,
		height: 2,
		bounds: [10, 40, 13, 42],
		scale: 10000,
		nodata: -32768,
		unit: 'ndvi',
		values: btoa(String.fromCharCode(...bytes))
	};
}
const scale = { breaks: [0.2, 0.5], colors: ['#ff0000', 'rgb(0, 255, 0)', '#00f'], min: 0, max: 1 };

describe('a raster layer', () => {
	test('decodes to the values the server sent', () => {
		const grid = decodeRaster(raster());
		expect([...grid.data]).toEqual([1000, 2500, -32768, 4000, 6000, 9000]);
		expect(rasterValues(grid)).toEqual([0.1, 0.25, 0.4, 0.6, 0.9]);
	});

	test('samples evenly when the band is large', () => {
		// every second pixel (the one with no value is not a value), then the band's
		// lowest and highest, which the sample may have stepped over
		expect(rasterValues(decodeRaster(raster()), 3)).toEqual([0.1, 0.6, 0.1, 0.9]);
	});

	test('paints each pixel its class and leaves a gap transparent', () => {
		const pixels = paintRaster(decodeRaster(raster()), scale);
		const at = (i: number) => [...pixels.slice(i * 4, i * 4 + 4)];
		expect(at(0)).toEqual([255, 0, 0, 255]);
		// a value on a break is in the class above it, as the other maps paint
		expect(classOf(0.2, scale.breaks)).toBe(1);
		expect(at(1)).toEqual([0, 255, 0, 255]);
		expect(at(2)).toEqual([0, 0, 0, 0]);
		expect(at(5)).toEqual([0, 0, 255, 255]);
	});

	test('reads the pixel under a place', () => {
		const grid = decodeRaster(raster());
		expect(valueAt(grid, 10.5, 41.9)).toBe(0.1);
		expect(valueAt(grid, 12.9, 40.1)).toBe(0.9);
		// the gap, and outside the band
		expect(valueAt(grid, 12.5, 41.9)).toBeNull();
		expect(valueAt(grid, 13.5, 41)).toBeNull();
		expect(valueAt(grid, 11, 42.5)).toBeNull();
	});

	test('splits rows evenly on the map, not in degrees', () => {
		const tall = { ...decodeRaster(raster()), bounds: [10, 0, 13, 80] as const };
		// 40° is half-way in degrees, and still in the northern row on the map
		expect(valueAt(tall, 10.5, 60)).toBe(0.1);
		expect(valueAt(tall, 10.5, 40)).toBe(0.4);
	});

	test('names its corners from the north-west, clockwise', () => {
		expect(cornersOf(decodeRaster(raster()))).toEqual([
			[10, 42],
			[13, 42],
			[13, 40],
			[10, 40]
		]);
	});

	test('reads the palettes’ two spellings of a colour', () => {
		expect(rgbOf('#0af')).toEqual([0, 170, 255]);
		expect(rgbOf('#102030')).toEqual([16, 32, 48]);
		expect(rgbOf('rgb(1, 2, 3)')).toEqual([1, 2, 3]);
		expect(() => rgbOf('teal')).toThrow();
	});
});
