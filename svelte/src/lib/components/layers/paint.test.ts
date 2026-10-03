import { describe, expect, it } from 'vitest';
import {
	CHOROPLETH_SEAM,
	CIRCLE_SHAPE,
	HOVER,
	HOVER_ACCENT,
	HOVER_HALO,
	NO_DATA_COLOR,
	STROKE_SHAPE,
	choroplethCirclePaint,
	choroplethFillPaint,
	circlePaint,
	fillPaint,
	hoverCase,
	hoverValue,
	linePaint,
	presentOf,
	zoomWidth,
	type ResolvedLayerStyle
} from './paint';
import type { ChoroplethScale } from '#lib/choropleth/index.js';

/** A literal classed scale — the render adapters consume a `ChoroplethScale`; their
 *  tests build one directly (the scale BUILDER is tested in `#lib/choropleth/index.js`). */
function scaleOf(breaks: number[], min: number, max: number): ChoroplethScale {
	const colors = Array.from({ length: breaks.length + 1 }, (_, i) => `c${i}`);
	return { breaks, colors, min, max };
}

const style = (over: Partial<ResolvedLayerStyle> = {}): ResolvedLayerStyle => ({
	color: '#123456',
	size: 2,
	opacity: 0.85,
	...over
});

describe('zoomWidth', () => {
	it('anchors the pixel value to the reference zoom with linear interpolation', () => {
		// STROKE_SHAPE is normalized to 1.0 at z14, so px=2 ⇒ exactly 2 at z14.
		expect(zoomWidth(STROKE_SHAPE, 2, true)).toEqual([
			'interpolate',
			['linear'],
			['zoom'],
			6,
			0.5,
			10,
			1,
			14,
			2,
			18,
			4
		]);
	});

	it('returns a flat exact pixel value when zoom-scaling is off', () => {
		expect(zoomWidth(STROKE_SHAPE, 2, false)).toBe(2);
		expect(zoomWidth(CIRCLE_SHAPE, 7, false)).toBe(7);
	});
});

describe('linePaint', () => {
	it('hover-recolors the line and restores opacity; width stays the plain top-level zoom interpolation', () => {
		const p = linePaint(style({ color: '#ff0000', size: 2, opacity: 0.45 }), true);
		expect(p!['line-color']).toEqual(hoverCase('#ff0000', HOVER_ACCENT.dark));
		expect(p!['line-width']).toEqual(zoomWidth(STROKE_SHAPE, 2, true));
		expect(p!['line-opacity']).toEqual(hoverCase(0.45, 1));
	});

	it('takes the hover accent from the app theme, so the lift reads on either basemap', () => {
		const s = style({ color: '#ff0000' });
		expect(linePaint(s, true, 'light')!['line-color']).toEqual(
			hoverCase('#ff0000', HOVER_ACCENT.light)
		);
		expect(linePaint(s, true, 'dark')!['line-color']).toEqual(
			hoverCase('#ff0000', HOVER_ACCENT.dark)
		);
		expect(HOVER_ACCENT.light).not.toBe(HOVER_ACCENT.dark);
	});

	it('different per-layer sizes produce different widths', () => {
		expect(linePaint(style({ size: 2 }), true)!['line-width']).not.toEqual(
			linePaint(style({ size: 4 }), true)!['line-width']
		);
	});

	it('collapses to an exact pixel width when zoom-scaling is off', () => {
		expect(linePaint(style({ size: 3 }), false)!['line-width']).toBe(3);
	});
});

describe('fillPaint', () => {
	it('hover-brightens the fill + recolors the outline; outline width is plain zoom', () => {
		const { fill, outline } = fillPaint(style({ color: '#00ff00', size: 1, opacity: 0.4 }), true);
		expect(fill!['fill-color']).toBe('#00ff00');
		expect(fill!['fill-opacity']).toEqual(hoverCase(0.4, 0.4 + HOVER.opacityBoost));
		expect(outline!['line-color']).toEqual(hoverCase('#00ff00', HOVER_ACCENT.dark));
		expect(outline!['line-width']).toEqual(zoomWidth(STROKE_SHAPE, 1, true));
	});

	it('themes the outline hover accent', () => {
		const { outline } = fillPaint(style({ color: '#00ff00' }), true, 'light');
		expect(outline!['line-color']).toEqual(hoverCase('#00ff00', HOVER_ACCENT.light));
	});

	it('clamps the hovered fill opacity to 1', () => {
		const { fill } = fillPaint(style({ opacity: 0.9 }), true);
		expect(fill!['fill-opacity']).toEqual(hoverCase(0.9, 1));
	});
});

describe('circlePaint', () => {
	it('keeps a plain zoom radius; hover makes it fully opaque + adds a contrasting halo', () => {
		const p = circlePaint(style({ color: '#0000ff', size: 5, opacity: 0.5 }), true);
		expect(p!['circle-color']).toBe('#0000ff');
		expect(p!['circle-radius']).toEqual(zoomWidth(CIRCLE_SHAPE, 5, true));
		expect(p!['circle-opacity']).toEqual(hoverCase(0.5, 1));
		expect(p!['circle-stroke-color']).toBe(HOVER_HALO.dark);
		expect(p!['circle-stroke-width']).toEqual(hoverCase(0, HOVER.haloWidth));
	});

	it('themes the halo', () => {
		expect(circlePaint(style({}), true, 'light')!['circle-stroke-color']).toBe(HOVER_HALO.light);
		expect(HOVER_HALO.light).not.toBe(HOVER_HALO.dark);
	});
});

describe('hoverCase', () => {
	it('is a feature-state.hover switch: hot when hovered, base otherwise', () => {
		expect(hoverCase('a', 'b')).toEqual([
			'case',
			['boolean', ['feature-state', 'hover'], false],
			'b',
			'a'
		]);
	});
});

describe('choroplethFillPaint', () => {
	it('builds a step expression over the attribute with a no-data fallback', () => {
		const scale = scaleOf([2, 4, 6], 0, 8);
		const { fill, outline } = choroplethFillPaint('population_total', scale, 0.7);
		// fill-color is a case(has attr → step(...), NO_DATA_COLOR).
		const color = fill!['fill-color'] as unknown[];
		expect(color[0]).toBe('case');
		expect(color[1]).toEqual(['has', 'population_total']);
		expect(color[3]).toBe(NO_DATA_COLOR);
		const step = color[2] as unknown[];
		expect(step[0]).toBe('step');
		expect(step[1]).toEqual(['to-number', ['get', 'population_total']]);
		// Opacity is hover-aware, like the flat fill.
		expect(fill!['fill-opacity']).toEqual(hoverCase(0.7, 0.7 + HOVER.opacityBoost));
		// Subtle (faint, not the solid layer colour) outline so a dense grid
		// doesn't turn into an opaque mesh that hides the ramp.
		expect(outline!['line-color']).toEqual(hoverCase(CHOROPLETH_SEAM.dark, HOVER_ACCENT.dark));
	});

	it('flips the seam and the hover accent with the app theme', () => {
		// The seam is faint-light on the dark basemap; on the pale one it has to
		// invert or the cell boundaries disappear.
		const { outline } = choroplethFillPaint(
			'population_total',
			scaleOf([2, 4, 6], 0, 8),
			0.7,
			true,
			'light'
		);
		expect(outline!['line-color']).toEqual(hoverCase(CHOROPLETH_SEAM.light, HOVER_ACCENT.light));
		expect(CHOROPLETH_SEAM.light).not.toBe(CHOROPLETH_SEAM.dark);
	});

	it('uses a flat single colour for a degenerate (no-break) scale', () => {
		const scale = scaleOf([], 3, 3);
		const { fill } = choroplethFillPaint('population_total', scale, 0.7);
		const color = fill!['fill-color'] as unknown[];
		// case(has → <single colour string>, NO_DATA_COLOR) — no step expression.
		expect(typeof color[2]).toBe('string');
	});
});

describe('hover paint is MapLibre-legal', () => {
	// Regression for: `"zoom" expression may only be used as input to a top-level
	// step/interpolate`. No single paint property may contain BOTH a `["zoom"]`
	// interpolation and a `["feature-state"]` — hover lives on non-zoom properties.
	const has = (v: unknown, token: string) => JSON.stringify(v ?? null).includes(token);

	it('no property mixes a zoom interpolation with feature-state', () => {
		const { fill, outline } = fillPaint(style(), true);
		const c = circlePaint(style(), true);
		const l = linePaint(style(), true);
		const props = [
			fill!['fill-opacity'],
			outline!['line-color'],
			outline!['line-width'],
			l!['line-color'],
			l!['line-width'],
			l!['line-opacity'],
			c!['circle-radius'],
			c!['circle-opacity'],
			c!['circle-stroke-width']
		];
		for (const p of props) {
			expect(has(p, 'zoom') && has(p, 'feature-state')).toBe(false);
		}
	});
});

describe('choroplethCirclePaint', () => {
	it('colours circles by a step over the attribute with a no-data fallback', () => {
		const scale = scaleOf([2, 4], 0, 6);
		const p = choroplethCirclePaint('sp_distance_fresh_food_m', scale, 0.85, 4, true);
		const color = p!['circle-color'] as unknown[];
		expect(color[0]).toBe('case');
		expect(color[1]).toEqual(['has', 'sp_distance_fresh_food_m']);
		expect(color[3]).toBe(NO_DATA_COLOR);
		const step = color[2] as unknown[];
		expect(step[0]).toBe('step');
		expect(p!['circle-radius']).toEqual(zoomWidth(CIRCLE_SHAPE, 4, true));
		expect(p!['circle-opacity']).toEqual(hoverCase(0.85, 1));
	});
});

describe("a 'none' value reference", () => {
	it('is never present, so every feature falls to the no-data colour', () => {
		// The guard against painting per-cell values onto aggregate blocks: below
		// a pyramid layer's native zoom a block carries one member cell's id, so
		// a per-cell choropleth would state one cell's value for the whole block.
		expect(presentOf({ kind: 'none' })).toBe(false);
		const { fill } = choroplethFillPaint(
			{ kind: 'none' },
			{ breaks: [1, 2], colors: ['#000', '#111', '#222'] } as ChoroplethScale,
			1
		);
		const color = fill?.['fill-color'] as unknown as unknown[];
		expect(color[0]).toBe('case');
		expect(color[1]).toBe(false);
		expect(color[3]).toBe(NO_DATA_COLOR);
	});
});

describe('hoverValue', () => {
	const baked = { kind: 'property', key: 'access' } as const;
	const joined = { kind: 'state', key: 'v' } as const;

	it('reads a baked metric from the tile property, not feature-state', () => {
		// The production bug: baked metrics set no feature-state, so a hover that
		// read only state reported nothing for every painted cell.
		expect(hoverValue({ properties: { access: 42 }, state: {} }, baked)).toBe(42);
	});

	it('reads a joined metric from feature-state, not the tile property', () => {
		expect(hoverValue({ properties: { v: 1 }, state: { v: 7 } }, joined)).toBe(7);
	});

	it.each([
		['a missing value', { properties: {} }],
		['a null value', { properties: { access: null } }],
		['a non-finite value', { properties: { access: Number.NaN } }],
		['a non-numeric value', { properties: { access: '42' } }],
		['no feature at all', undefined]
	])('reports nothing for %s', (_label, feature) => {
		expect(hoverValue(feature, baked)).toBeNull();
	});

	it('reports nothing where the paint claims no value', () => {
		const feature = { properties: { access: 42 } };
		expect(hoverValue(feature, { kind: 'none' })).toBeNull();
		expect(hoverValue(feature, baked, { aggregate: true })).toBeNull();
		expect(hoverValue(feature, baked, { hideBelowValue: 50 })).toBeNull();
		expect(hoverValue(feature, baked, { hideBelowValue: 42 })).toBe(42);
	});
});
