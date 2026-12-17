import { describe, expect, it } from 'vitest';
import { schemeTableau10 } from 'd3-scale-chromatic';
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
	const cat = (id: string) => ({ id, label: id });
	const builtIns = BUILT_IN_POI_CATEGORIES.map(cat);
	const custom = ['pharmacy', 'kiosk', 'bakery'].map(cat);

	it('keeps a built-in colour whatever else is present', () => {
		expect(poiCategoryColor([cat('bar')], 'bar')).toBe(
			poiCategoryColor([...builtIns, ...custom], 'bar')
		);
	});
	it('gives 9 built-ins and 3 operator categories 12 colours, none of the operator ones Tableau10', () => {
		const all = [...builtIns, ...custom];
		const colours = all.map((c) => poiCategoryColor(all, c.id));
		expect(new Set(colours).size).toBe(12);
		for (const c of custom) expect(schemeTableau10).not.toContain(poiCategoryColor(all, c.id));
	});
	it('is stable for the same operator set, in any order', () => {
		const reversed = [...custom].reverse();
		for (const c of custom)
			expect(poiCategoryColor(reversed, c.id)).toBe(poiCategoryColor(custom, c.id));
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
