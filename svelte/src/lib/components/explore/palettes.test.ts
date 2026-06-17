import { describe, expect, it } from 'vitest';
import { PALETTES, DEFAULT_PALETTE_ID, paletteRamp, CHOROPLETH_RAMP } from './palettes';
import { DEFAULT_PREFS } from './paint';

describe('choropleth palettes', () => {
	it('every palette preview has CHOROPLETH_RAMP.length class colours', () => {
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
		expect(DEFAULT_PREFS.palette).toBe(DEFAULT_PALETTE_ID);
	});

	it('paletteRamp falls back to the built-in Blues ramp for unknown/missing ids', () => {
		expect(paletteRamp('nonsense')).toEqual(CHOROPLETH_RAMP);
		expect(paletteRamp(undefined)).toEqual(CHOROPLETH_RAMP);
	});

	it('the blues scheme reproduces the historical default ramp at 7 classes', () => {
		expect(paletteRamp('blues', 7)).toEqual(CHOROPLETH_RAMP);
	});

	it('class count drives the ramp length (5 vs 7) for schemes and interpolators', () => {
		expect(paletteRamp('blues', 5)).toHaveLength(5);
		expect(paletteRamp('viridis', 5)).toHaveLength(5);
		expect(paletteRamp('viridis', 7)).toHaveLength(7);
	});

	it('a perceptual palette resolves to sampled colour strings', () => {
		const viridis = paletteRamp('viridis', 7);
		expect(viridis).toHaveLength(7);
		expect(viridis).not.toEqual(CHOROPLETH_RAMP);
		for (const c of viridis) expect(c).toMatch(/^#|^rgb/);
	});
});
