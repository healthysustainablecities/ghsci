import { describe, expect, it } from 'vitest';
import {
	CHOROPLETH_RAMP,
	CIRCLE_SHAPE,
	HOVER,
	NO_DATA_COLOR,
	STROKE_SHAPE,
	choroplethCirclePaint,
	choroplethFillPaint,
	choroplethScaleFromMeta,
	choroplethScaleFromValues,
	colorForValue,
	circlePaint,
	fillPaint,
	hoverCase,
	linePaint,
	zoomWidth,
	type ResolvedLayerStyle
} from './paint';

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
	it('hover-recolors the line; width stays the plain top-level zoom interpolation', () => {
		const p = linePaint(style({ color: '#ff0000', size: 2 }), true);
		expect(p!['line-color']).toEqual(hoverCase('#ff0000', HOVER.color));
		expect(p!['line-width']).toEqual(zoomWidth(STROKE_SHAPE, 2, true));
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
		expect(outline!['line-color']).toEqual(hoverCase('#00ff00', HOVER.color));
		expect(outline!['line-width']).toEqual(zoomWidth(STROKE_SHAPE, 1, true));
	});

	it('clamps the hovered fill opacity to 1', () => {
		const { fill } = fillPaint(style({ opacity: 0.9 }), true);
		expect(fill!['fill-opacity']).toEqual(hoverCase(0.9, 1));
	});
});

describe('circlePaint', () => {
	it('keeps a plain zoom radius; hover makes it fully opaque + adds a white halo', () => {
		const p = circlePaint(style({ color: '#0000ff', size: 5, opacity: 0.5 }), true);
		expect(p!['circle-color']).toBe('#0000ff');
		expect(p!['circle-radius']).toEqual(zoomWidth(CIRCLE_SHAPE, 5, true));
		expect(p!['circle-opacity']).toEqual(hoverCase(0.5, 1));
		expect(p!['circle-stroke-color']).toBe(HOVER.haloColor);
		expect(p!['circle-stroke-width']).toEqual(hoverCase(0, HOVER.haloWidth));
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

describe('choroplethScaleFromMeta', () => {
	it('maps server breaks to one more colour than breaks', () => {
		const s = choroplethScaleFromMeta({ breaks: [1, 16], min: 0, max: 554 });
		expect(s.breaks).toEqual([1, 16]);
		expect(s.colors).toHaveLength(3); // breaks.length + 1
		expect(s.min).toBe(0);
		expect(s.max).toBe(554);
	});

	it('collapses to a single colour for a degenerate (no-break) scale', () => {
		const s = choroplethScaleFromMeta({ breaks: [], min: 5, max: 5 });
		expect(s.colors).toHaveLength(1);
	});

	it('never exceeds the ramp length', () => {
		const s = choroplethScaleFromMeta({ breaks: [1, 2, 3, 4, 5, 6, 7], min: 0, max: 10 });
		expect(s.colors.length).toBeLessThanOrEqual(CHOROPLETH_RAMP.length);
	});
});

describe('choroplethFillPaint', () => {
	it('builds a step expression over the attribute with a no-data fallback', () => {
		const scale = choroplethScaleFromMeta({ breaks: [2, 4, 6], min: 0, max: 8 });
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
		expect(outline!['line-color']).toEqual(hoverCase('rgba(255,255,255,0.35)', HOVER.color));
	});

	it('uses a flat single colour for a degenerate (no-break) scale', () => {
		const scale = choroplethScaleFromMeta({ breaks: [], min: 3, max: 3 });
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
			c!['circle-radius'],
			c!['circle-opacity'],
			c!['circle-stroke-width']
		];
		for (const p of props) {
			expect(has(p, 'zoom') && has(p, 'feature-state')).toBe(false);
		}
	});
});

describe('colorForValue', () => {
	// breaks [150, 250] → 3 classes: [-∞,150) [150,250) [250,∞)
	const scale = choroplethScaleFromMeta({ breaks: [150, 250], min: 100, max: 300 });

	it('mirrors the MapLibre step: value < first break → first colour', () => {
		expect(colorForValue(scale, 100)).toBe(scale.colors[0]);
		expect(colorForValue(scale, 149.9)).toBe(scale.colors[0]);
	});

	it('a value on a break belongs to the upper class (step is left-closed)', () => {
		expect(colorForValue(scale, 150)).toBe(scale.colors[1]);
		expect(colorForValue(scale, 200)).toBe(scale.colors[1]);
		expect(colorForValue(scale, 250)).toBe(scale.colors[2]);
	});

	it('value ≥ last break → last colour', () => {
		expect(colorForValue(scale, 300)).toBe(scale.colors[2]);
		expect(colorForValue(scale, 9999)).toBe(scale.colors[2]);
	});

	it('a single-class scale (no breaks) always returns the one colour', () => {
		const flat = choroplethScaleFromMeta({ breaks: [], min: 0, max: 10 });
		expect(colorForValue(flat, -5)).toBe(flat.colors[0]);
		expect(colorForValue(flat, 5)).toBe(flat.colors[0]);
	});
});

describe('choroplethScaleFromValues', () => {
	it('builds quantile breaks + one more colour than breaks', () => {
		const s = choroplethScaleFromValues([0, 1, 2, 3, 4, 5, 6, 7, 8, 9], 5);
		expect(s.min).toBe(0);
		expect(s.max).toBe(9);
		expect(s.breaks.length).toBe(4); // classes - 1
		expect(s.colors.length).toBe(s.breaks.length + 1);
		for (let i = 1; i < s.breaks.length; i++) expect(s.breaks[i]).toBeGreaterThan(s.breaks[i - 1]);
		expect(s.breaks[0]).toBeGreaterThan(s.min);
		expect(s.breaks.at(-1)!).toBeLessThan(s.max);
	});

	it('collapses to a single class for a constant metric (no interior breaks)', () => {
		const s = choroplethScaleFromValues([5, 5, 5, 5]);
		expect(s.breaks).toEqual([]);
		expect(s.colors).toHaveLength(1);
		expect(s.min).toBe(5);
		expect(s.max).toBe(5);
	});

	it('ignores non-finite values', () => {
		const s = choroplethScaleFromValues([Number.NaN, 1, Number.POSITIVE_INFINITY, 9], 3);
		expect(s.min).toBe(1);
		expect(s.max).toBe(9);
	});

	it('empty input → degenerate single-colour scale', () => {
		const s = choroplethScaleFromValues([]);
		expect(s.colors).toHaveLength(1);
		expect(s.breaks).toEqual([]);
	});
});

describe('choroplethCirclePaint', () => {
	it('colours circles by a step over the attribute with a no-data fallback', () => {
		const scale = choroplethScaleFromMeta({ breaks: [2, 4], min: 0, max: 6 });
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
