import { expect, test } from 'vitest';
import { matchesWords } from './search.js';

test('every typed word is part of the texts, whatever the case and the accents', () => {
	expect(matchesWords('poblacion', ['Densidad de población'])).toBe(true);
	expect(matchesWords('FOOD fresh', ['Food market', 'Access to a fresh food market'])).toBe(true);
	expect(matchesWords('food heat', ['Food market'])).toBe(false);
	expect(matchesWords('  ', ['anything'])).toBe(true);
});

test('letters scattered over the texts are no match', () => {
	const stop = ['Any stop', 'Any public transport stop within a 500 m walk.', null];
	expect(matchesWords('bar', stop)).toBe(false);
	expect(matchesWords('zzz', stop)).toBe(false);
});
