import { describe, expect, it } from 'vitest';
import { PALETTES, DEFAULT_PALETTE_ID, paletteRamp } from './palettes';
import { CHOROPLETH_RAMP, DEFAULT_PREFS } from './paint';

describe('choropleth palettes', () => {
	it('every palette has exactly CHOROPLETH_RAMP.length class colours', () => {
		for (const p of PALETTES) expect(p.ramp).toHaveLength(CHOROPLETH_RAMP.length);
	});

	it('palette ids are unique', () => {
		const ids = PALETTES.map((p) => p.id);
		expect(new Set(ids).size).toBe(ids.length);
	});

	it('the default palette is one of the offered palettes', () => {
		expect(PALETTES.some((p) => p.id === DEFAULT_PALETTE_ID)).toBe(true);
	});

	it('the prefs default palette agrees with DEFAULT_PALETTE_ID', () => {
		// paint.ts keeps the literal to avoid a paint↔palettes import cycle; this
		// guards that the two stay in lockstep.
		expect(DEFAULT_PREFS.palette).toBe(DEFAULT_PALETTE_ID);
	});

	it('paletteRamp falls back to the built-in Blues ramp for unknown/missing ids', () => {
		expect(paletteRamp('nonsense')).toEqual(CHOROPLETH_RAMP);
		expect(paletteRamp(undefined)).toEqual(CHOROPLETH_RAMP);
	});

	it('the blues palette reproduces the historical default ramp', () => {
		expect(paletteRamp('blues')).toEqual(CHOROPLETH_RAMP);
	});

	it('a perceptual palette resolves to its sampled colours', () => {
		const viridis = paletteRamp('viridis');
		expect(viridis).toHaveLength(CHOROPLETH_RAMP.length);
		expect(viridis).not.toEqual(CHOROPLETH_RAMP);
		// d3 returns hex (#rrggbb) or rgb(...) — every entry is a non-empty colour string.
		for (const c of viridis) expect(c).toMatch(/^#|^rgb/);
	});
});
