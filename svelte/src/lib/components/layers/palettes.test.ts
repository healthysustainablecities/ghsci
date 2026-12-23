import { describe, expect, it } from 'vitest';
import { scaleColours } from '#lib/colours/index.js';
import { DEFAULT_PREFS } from './paint';
import { mapRamp, PALETTES } from './palettes';

/** WCAG relative luminance, of a hex or `rgb()` colour. */
const luminance = (colour: string) => {
	const channels = colour.startsWith('#')
		? [1, 3, 5].map((at) => parseInt(colour.slice(at, at + 2), 16))
		: colour.match(/\d+/g)!.map(Number);
	const [r, g, b] = channels.map((c) =>
		c / 255 <= 0.04045 ? c / 255 / 12.92 : ((c / 255 + 0.055) / 1.055) ** 2.4
	);
	return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};

const chosen = (mapColours: string) => ({ ...DEFAULT_PREFS, mapColours });

describe('the colours of an Analysis map', () => {
	it('are the shared scale of what it measures until the reader picks a palette', () => {
		expect(mapRamp(DEFAULT_PREFS, 'access', 5)).toEqual(scaleColours('access', 5));
		expect(mapRamp(DEFAULT_PREFS, 'midpoint', 5)).toEqual(scaleColours('midpoint', 5));
		const magma = mapRamp(chosen('magma'), 'access', 5);
		expect(magma).toEqual(mapRamp(chosen('magma'), 'midpoint', 5));
		expect(magma).not.toEqual(scaleColours('access', 5));
	});

	it('are by topic for an id the app no longer offers', () => {
		expect(mapRamp(chosen('turbo'), 'heat', 7)).toEqual(scaleColours('heat', 7));
	});

	it('get darker with the value in every palette: Turbo, a rainbow, cannot be one', () => {
		expect(PALETTES).toHaveLength(9);
		expect(new Set(PALETTES.map(({ id }) => id)).size).toBe(9);
		for (const { id, colours } of PALETTES)
			for (let n = 3; n <= 9; n += 1) {
				const lightness = colours(n).map(luminance);
				expect(lightness, id).toHaveLength(n);
				lightness.slice(1).forEach((l, i) => expect(l, `${id} ${n}`).toBeLessThan(lightness[i]));
			}
	});
});
