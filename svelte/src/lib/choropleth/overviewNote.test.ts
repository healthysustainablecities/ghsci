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

	it('silent without a pyramid layer, a reported zoom, or a baked metric', () => {
		expect(overviewNoteKind({ ...base, nativeMinZoom: null })).toBeNull();
		expect(overviewNoteKind({ ...base, mapZoom: null })).toBeNull();
		expect(overviewNoteKind({ ...base, baked: false })).toBeNull();
	});
});
