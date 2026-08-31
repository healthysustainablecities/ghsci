import { describe, expect, it } from 'vitest';
import { overviewNoteKind } from './overviewNote';

const base = { nativeMinZoom: 12, mapZoom: 8, baked: true, unit: 'score_0_100' };

describe('overviewNoteKind', () => {
	it('population-weighted note for baked access scores below the switch', () => {
		expect(overviewNoteKind(base)).toBe('pop_weighted');
	});

	it('plain-averaged note for other baked units below the switch', () => {
		expect(overviewNoteKind({ ...base, unit: 'people_per_km2' })).toBe('averaged');
		expect(overviewNoteKind({ ...base, unit: null })).toBe('averaged');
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
