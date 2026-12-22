import { describe, expect, it } from 'vitest';
import { MAP_INK } from '#lib/components/project/home/profile.js';
import samples from '../../../../tests/fixtures/colour_samples.json';
import {
	rangeOfMetric,
	scaleColours,
	type ScaleName,
	scaleOfLayer,
	scaleOfMetric
} from './index.js';

// Machado et al. (2009), full severity, on linear RGB.
const VISION = {
	normal: [1, 0, 0, 0, 1, 0, 0, 0, 1],
	protan: [
		0.152286, 1.052583, -0.204868, 0.114503, 0.786281, 0.099216, -0.003882, -0.048116, 1.051998
	],
	deutan: [
		0.367322, 0.860646, -0.227968, 0.280085, 0.672501, 0.047413, -0.01182, 0.04294, 0.968881
	],
	tritan: [
		1.255528, -0.076749, -0.178779, -0.078411, 0.930809, 0.147602, 0.004733, 0.691367, 0.3039
	]
};
/** A colour as `matrix`'s reader sees it, in OKLab. */
function seen(hex: string, matrix: number[]): number[] {
	const rgb = [1, 3, 5].map((at) => {
		const c = parseInt(hex.slice(at, at + 2), 16) / 255;
		return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
	});
	const [r, g, b] = [0, 3, 6].map((row) =>
		Math.min(
			1,
			Math.max(
				0,
				rgb.reduce((sum, c, i) => sum + c * matrix[row + i], 0)
			)
		)
	);
	const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
	const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
	const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
	return [
		0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s,
		1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s,
		0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s
	];
}

const apart = (a: string, b: string, matrix: number[]) => {
	const [x, y] = [seen(a, matrix), seen(b, matrix)];
	return Math.hypot(...x.map((value, i) => value - y[i]));
};

const SCALES = [...new Set(samples.map(({ scale }) => scale))] as ScaleName[];
const readers = Object.values(VISION);
const lightness = (hex: string) => seen(hex, VISION.normal)[0];
const falls = (colours: string[]) =>
	colours.every((colour, i) => i === 0 || lightness(colour) < lightness(colours[i - 1]));

describe('the shared scales', () => {
	it('are sampled as the report samples them', () => {
		for (const { scale, n, colours } of samples)
			expect(scaleColours(scale as ScaleName, n)).toEqual(colours);
		expect(scaleColours('access', 4, true)).toEqual(scaleColours('access', 4).reverse());
	});

	it('keep five classes apart from each other and from both basemaps, colour-blind or not', () => {
		for (const scale of SCALES) {
			const colours = scaleColours(scale, 5);
			for (const matrix of readers)
				colours.forEach((colour, i) => {
					for (const other of [...colours.slice(i + 1), '#f2f3f0', '#0e0e0e'])
						expect(apart(colour, other, matrix), `${scale} ${colour} ${other}`).toBeGreaterThan(
							0.07
						);
				});
		}
	});

	it('get darker as the value rises, or towards both ends of a midpoint', () => {
		for (const scale of SCALES.filter((name) => name !== 'midpoint'))
			for (let n = 3; n <= 9; n += 1) expect(falls(scaleColours(scale, n)), scale).toBe(true);
		const [low, , middle, , high] = scaleColours('midpoint', 5).map(lightness);
		expect(Math.max(low, high)).toBeLessThan(middle);
	});

	it('leave the grey of no result to the squares without one', () => {
		for (const [grey, basemap] of [
			[MAP_INK.light.noResult, '#f2f3f0'],
			[MAP_INK.dark.noResult, '#0e0e0e']
		])
			for (const matrix of readers) {
				// Four classes of walking distance; fewer where the search ended sooner.
				for (const colour of scaleColours('access', 4))
					expect(apart(grey, colour, matrix)).toBeGreaterThan(0.07);
				expect(apart(grey, basemap, matrix)).toBeGreaterThan(0.23);
			}
	});
});

it("gives a metric its own scale, or its topic's", () => {
	expect(scaleOfMetric('sp_access_bar_score', 'access')).toBe('access');
	expect(scaleOfMetric('sp_walkability_index', 'walkability')).toBe('midpoint');
	expect(rangeOfMetric('sp_walkability_index')).toEqual([-6, 6]);
	expect(rangeOfMetric('sp_access_bar_score')).toBeNull();
	// From a newer server: still a map.
	expect(scaleOfMetric('new_metric', 'new_topic')).toBe('amount');
	expect(scaleOfLayer('heat_lst')).toBe('heat');
	expect(scaleOfLayer('new_layer')).toBe('amount');
});
