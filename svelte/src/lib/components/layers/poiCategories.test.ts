import { describe, expect, it } from 'vitest';
import { poiColorExpression, poiFilter } from './poiCategories';

const cats = [
	{ id: 'bar', label: 'Bar' },
	{ id: 'kiosk', label: 'Kiosk' }
];

describe('poiFilter', () => {
	it('is no filter when nothing is hidden', () => {
		expect(poiFilter(new Set())).toBeNull();
	});
	it('hides the unticked categories', () => {
		expect(poiFilter(new Set(['bar']))).toEqual([
			'!',
			['in', ['get', 'category_id'], ['literal', ['bar']]]
		]);
	});
});

describe('poiColorExpression', () => {
	it('matches on the category with distinct colours and a fallback', () => {
		const expr = poiColorExpression(cats) as unknown[];
		expect(expr.slice(0, 2)).toEqual(['match', ['get', 'category_id']]);
		expect(expr[2]).toBe('bar');
		expect(expr[4]).toBe('kiosk');
		expect(expr[3]).not.toBe(expr[5]);
		expect(expr).toHaveLength(7);
	});
});
