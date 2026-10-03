import { describe, it, expect } from 'vitest';
import { stripDictParams, paramDefaults, paramOverride, hasParams } from './indicatorParams';
import type { IndicatorListItem } from '#lib/api/indicators.js';

describe('stripDictParams', () => {
	it('drops additionalProperties dict params + model title/description, keeps scalars/enums', () => {
		const { schema, dictParams } = stripDictParams({
			title: 'DailyLivingParams',
			description: 'model docstring',
			type: 'object',
			additionalProperties: false,
			properties: {
				formula: { enum: ['sum', 'weighted_mean'], default: 'sum', type: 'string' },
				weights: { type: 'object', additionalProperties: { type: 'number' } }
			}
		});
		expect(dictParams).toEqual(['weights']);
		expect(Object.keys(schema.properties as object)).toEqual(['formula']);
		expect(schema).not.toHaveProperty('title');
		expect(schema).not.toHaveProperty('description');
		expect(schema.type).toBe('object');
	});

	it('returns empty properties + no dicts for an empty/absent schema', () => {
		expect(stripDictParams({}).dictParams).toEqual([]);
		expect(stripDictParams({}).schema.properties).toEqual({});
		expect(stripDictParams(undefined).schema.properties).toEqual({});
	});
});

describe('paramDefaults', () => {
	it('maps params that declare a default', () => {
		const { schema } = stripDictParams({
			properties: {
				a: { type: 'number', default: 12 },
				b: { enum: ['x', 'y'], default: 'x', type: 'string' },
				c: { type: 'number' } // no default
			}
		});
		expect(paramDefaults(schema)).toEqual({ a: 12, b: 'x' });
	});
});

describe('paramOverride', () => {
	const defaults = { a: 12, b: 'x' };
	it('stores only non-empty, non-default values', () => {
		// a kept at default → omitted; b changed → stored; c empty → omitted
		expect(paramOverride({ a: 12, b: 'y', c: '' }, defaults)).toEqual({ b: 'y' });
	});
	it("drops ''/null/undefined, keeps 0 and false", () => {
		expect(paramOverride({ a: 0, b: false, c: null, d: undefined, e: '' }, {})).toEqual({
			a: 0,
			b: false
		});
	});
});

describe('hasParams (unchanged)', () => {
	it('is true only when the schema has properties', () => {
		const mk = (parameters_schema: unknown) => ({ parameters_schema }) as IndicatorListItem;
		expect(hasParams(mk({ properties: { x: { type: 'number' } } }))).toBe(true);
		expect(hasParams(mk({ properties: {} }))).toBe(false);
		expect(hasParams(mk({}))).toBe(false);
	});
});
