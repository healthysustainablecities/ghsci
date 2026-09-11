import { describe, expect, it } from 'vitest';
import { overviewNoteKind } from './overviewNote';

const base = { nativeMinZoom: 12, mapZoom: 8, baked: true, aggregationMethod: 'weighted_mean' };

describe('overviewNoteKind', () => {
	it('population-weighted note for baked access scores below the switch', () => {
		expect(overviewNoteKind(base)).toBe('pop_weighted');
	});

	it('plain-averaged note for non-weighted methods below the switch', () => {
		expect(overviewNoteKind({ ...base, aggregationMethod: 'mean' })).toBe('averaged');
		expect(overviewNoteKind({ ...base, aggregationMethod: null })).toBe('averaged');
	});

	it('weighted densities get the population-weighted note too', () => {
		// people_per_km2 slugs declare weighted_mean — the message must follow
		// the declaration, not the unit.
		expect(overviewNoteKind({ ...base, aggregationMethod: 'weighted_mean' })).toBe('pop_weighted');
	});

	it('silent at or above the native switch — the map shows real cells', () => {
		expect(overviewNoteKind({ ...base, mapZoom: 12 })).toBeNull();
		expect(overviewNoteKind({ ...base, mapZoom: 15.3 })).toBeNull();
	});

	it('silent without a pyramid layer or a reported zoom', () => {
		expect(overviewNoteKind({ ...base, nativeMinZoom: null })).toBeNull();
		expect(overviewNoteKind({ ...base, mapZoom: null })).toBeNull();
	});

	it('says so when the metric is not in the tiles — it cannot be painted', () => {
		// The blocks below the switch carry one member cell's id, so per-cell
		// values would colour a whole block with one cell's value. Silence here
		// used to leave a misleading map unexplained.
		expect(overviewNoteKind({ ...base, baked: false })).toBe('unbaked');
		expect(overviewNoteKind({ ...base, baked: false, aggregationMethod: 'mean' })).toBe('unbaked');
		// Above the switch the real cells are on screen and it paints normally.
		expect(overviewNoteKind({ ...base, baked: false, mapZoom: 12 })).toBeNull();
	});
});
