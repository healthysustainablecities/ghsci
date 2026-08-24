import { createExpression } from '@maplibre/maplibre-gl-style-spec';
import { describe, expect, it } from 'vitest';
import { choroplethOpacityExpr, type OpacityOptions } from './choroplethOpacity';

// Evaluate through MapLibre's own parser rather than asserting the expression's
// shape: the bug this guards against was semantic (a null value read as zero), and
// a structural assertion would have happily passed.
function opacityOf(state: Record<string, unknown>, options: Partial<OpacityOptions> = {}) {
	const expr = choroplethOpacityExpr({
		attr: { kind: 'state', key: 'v' },
		range: null,
		...options
	});
	const parsed = createExpression(expr);
	if (parsed.result === 'error') throw new Error(parsed.value.map((e) => e.message).join('; '));
	return parsed.value.evaluate({ zoom: 12 }, { type: 'Polygon', properties: {} }, state);
}

// The baked path: the value is a tile PROPERTY, and no feature-state is ever set.
function bakedOpacityOf(
	properties: Record<string, unknown>,
	options: Partial<OpacityOptions> = {}
) {
	const expr = choroplethOpacityExpr({
		attr: { kind: 'property', key: 'v' },
		range: null,
		...options
	});
	const parsed = createExpression(expr);
	if (parsed.result === 'error') throw new Error(parsed.value.map((e) => e.message).join('; '));
	return parsed.value.evaluate({ zoom: 12 }, { type: 'Polygon', properties }, {});
}

describe('choroplethOpacityExpr', () => {
	it('parses as a valid MapLibre expression', () => {
		const parsed = createExpression(
			choroplethOpacityExpr({ attr: { kind: 'state', key: 'v' }, range: null })
		);
		expect(parsed.result).toBe('success');
	});

	it('hides a feature with no value at all', () => {
		// The tiles carry every cell, including buffer-ring ones outside the reporting
		// scope that /values omits. Those must not paint.
		expect(opacityOf({})).toBe(0);
	});

	it('shows a valued feature at the base opacity', () => {
		expect(opacityOf({ v: 42 })).toBeCloseTo(0.85);
	});

	it('shows a zero-valued feature when no floor is set', () => {
		// Zero is a real reading for most metrics — zero intersections, zero access.
		expect(opacityOf({ v: 0 })).toBeCloseTo(0.85);
	});

	it('hides a zero-valued feature under a floor', () => {
		// THE regression: on the population-density map 0 people/km² means an EMPTY
		// cell, and painting it makes the whole buffer read as inhabited.
		expect(opacityOf({ v: 0 }, { hideBelow: 1 })).toBe(0);
	});

	it('still hides a valueless feature under a floor', () => {
		// Order guard: `['to-number', null]` is 0, so if the has-value test did not
		// come first this would take the numeric branch instead of the hidden one.
		expect(opacityOf({}, { hideBelow: 1 })).toBe(0);
	});

	it('hides interpolation dust but keeps the first real reading', () => {
		// Why a floor and not `> 0`: the population grid is modelled, so empty ground
		// comes back either as an exact 0 or as dust like 0.0008 people/km² — eight
		// millionths of a person over a ~78 m cell. Both are empty; one person per
		// km² is the first value that is not.
		expect(opacityOf({ v: -5 }, { hideBelow: 1 })).toBe(0);
		expect(opacityOf({ v: 0.000843 }, { hideBelow: 1 })).toBe(0);
		expect(opacityOf({ v: 0.99 }, { hideBelow: 1 })).toBe(0);
		// Inclusive at the floor: a cell AT the threshold is populated, not empty.
		expect(opacityOf({ v: 1 }, { hideBelow: 1 })).toBeCloseTo(0.85);
		expect(opacityOf({ v: 2411 }, { hideBelow: 1 })).toBeCloseTo(0.85);
	});

	it('paints a zero when the floor is explicitly zero', () => {
		// `hideBelow: 0` is inclusive, so it is NOT a way to hide zeros — it is the
		// no-op a caller gets by passing a falsy number. Pinned so nobody reads the
		// option as a boolean.
		expect(opacityOf({ v: 0 }, { hideBelow: 0 })).toBeCloseTo(0.85);
	});

	it('dims features outside the brushed range and keeps those inside', () => {
		expect(opacityOf({ v: 50 }, { range: [10, 100] })).toBeCloseTo(0.85);
		expect(opacityOf({ v: 5 }, { range: [10, 100] })).toBeCloseTo(0.1);
	});

	it('never reveals a hidden feature through the brush or the hover branch', () => {
		expect(opacityOf({}, { range: [10, 100] })).toBe(0);
		expect(opacityOf({ hover: true })).toBe(0);
		expect(opacityOf({ v: 0, hover: true }, { hideBelow: 1 })).toBe(0);
	});

	it('lifts a hovered feature to full opacity', () => {
		expect(opacityOf({ v: 5, hover: true })).toBe(1);
	});

	it('scales everything by dim while a newer metric loads', () => {
		expect(opacityOf({ v: 42 }, { dim: 0.45 })).toBeCloseTo(0.85 * 0.45);
		// ...except the hidden branch, which stays fully hidden.
		expect(opacityOf({}, { dim: 0.45 })).toBe(0);
	});

	it('honours a base override, as the outline uses', () => {
		expect(opacityOf({ v: 42 }, { base: 1 })).toBe(1);
	});

	it('shows a baked feature whose value is a tile property, with no feature-state', () => {
		// THE regression: this expression hardcoded ['feature-state', attr]. On the baked
		// path nothing populates feature-state, so `shown` was false for every feature and
		// the whole choropleth painted at opacity 0 — a blank map over loaded tiles.
		expect(bakedOpacityOf({ v: 42 })).toBeCloseTo(0.85);
	});

	it('hides a baked feature that carries no such property', () => {
		expect(bakedOpacityOf({})).toBe(0);
	});

	it('applies the empty floor to a baked property too', () => {
		expect(bakedOpacityOf({ v: 0 }, { hideBelow: 1 })).toBe(0);
	});
});
