import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import {
	BUILT_IN_POI_CATEGORIES,
	poiCategoryColor,
	poiColorExpression,
	poiFilter
} from './poiCategories';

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

describe('poiCategoryColor', () => {
	it('depends on the id alone', () => {
		expect(poiColorExpression([cats[0]])).toContain(poiCategoryColor('bar'));
		expect(poiColorExpression(cats)).toContain(poiCategoryColor('bar'));
	});
	it('gives twelve categories twelve colours', () => {
		const ids = [...BUILT_IN_POI_CATEGORIES, 'kiosk', 'bakery', 'pharmacy'];
		expect(new Set(ids.map(poiCategoryColor)).size).toBe(ids.length);
	});
	it('keeps the built-in list in step with who_destinations.yaml', () => {
		const yaml = readFileSync(
			new URL('../../../../../src/ghsci/loaders/data/who_destinations.yaml', import.meta.url),
			'utf8'
		);
		const ids = [...yaml.matchAll(/^ {2}- id: (\w+)/gm)].map((m) => m[1]);
		expect([...BUILT_IN_POI_CATEGORIES]).toEqual(ids);
	});
});
