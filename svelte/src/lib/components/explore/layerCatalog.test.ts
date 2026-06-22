import { describe, expect, it } from 'vitest';
import { DEFAULT_PREFS, type MapPrefs } from './paint';
import {
	CATALOG_BY_SLUG,
	LAYER_CATALOG,
	attrLabel,
	layerPaint,
	paintLayerIds,
	resolveLayerStyle,
	tooltipFor
} from './layerCatalog';
import { fieldRow } from '$lib/components/map/tooltip';
import type { LayerManifestEntry } from '$lib/api/layers';

const prefs = (layers: MapPrefs['layers'] = {}): MapPrefs => ({ ...DEFAULT_PREFS, layers });

/** Minimal manifest entry for tooltipFor tests (only slug + choropleth_attribute
 *  matter). Classification is client-side now, so the entry just flags the attribute. */
const manifestLayer = (
	slug: string,
	choroplethAttribute: string | null = null
): LayerManifestEntry => ({
	type_slug: slug,
	name: slug,
	transport: 'geojson',
	count: 1,
	render_as: 'fill',
	color: '#000000',
	z_index: 0,
	minzoom: 0,
	cluster: false,
	default_visible: true,
	scenario_aware: false,
	choropleth_attribute: choroplethAttribute,
	geojson_url: null,
	tile_url_template: null
});

describe('LAYER_CATALOG', () => {
	it('covers the seven known layer slugs', () => {
		expect(Object.keys(CATALOG_BY_SLUG).sort()).toEqual(
			['grid_cell', 'network', 'open_space', 'poi', 'pt_stop', 'region', 'sample_point'].sort()
		);
	});

	it('presents grid_cell as Population while keeping the stable slug', () => {
		expect(CATALOG_BY_SLUG.grid_cell.slug).toBe('grid_cell');
		expect(CATALOG_BY_SLUG.grid_cell.name).toBe('Population');
	});

	it('fill and circle layers have a default opacity; line layers fall back to fully opaque', () => {
		for (const e of LAYER_CATALOG) {
			if (e.renderAs === 'line') expect(e.opacity).toBeUndefined();
			else expect(typeof e.opacity).toBe('number');
		}
	});
});

describe('resolveLayerStyle', () => {
	it('returns the catalog default when there is no override', () => {
		const s = resolveLayerStyle('region', undefined, DEFAULT_PREFS);
		expect(s).toEqual({ color: '#0ea5e9', size: 2, opacity: 1 }); // line ⇒ fallback opacity 1
	});

	it('takes catalog size + opacity for fill/circle layers', () => {
		expect(resolveLayerStyle('grid_cell', undefined, DEFAULT_PREFS)).toEqual({
			color: '#6366f1',
			size: 1,
			opacity: 0.85 // choropleth fill is near-opaque (a low overlay opacity washes the ramp out)
		});
		expect(resolveLayerStyle('poi', undefined, DEFAULT_PREFS)).toEqual({
			color: '#e15759',
			size: 5,
			opacity: 0.85
		});
	});

	it('lets each override key win independently', () => {
		const s = resolveLayerStyle('poi', undefined, prefs({ poi: { size: 9 } }));
		expect(s.size).toBe(9); // overridden
		expect(s.color).toBe('#e15759'); // catalog default
		expect(s.opacity).toBe(0.85); // catalog default
	});

	it('color precedence: override > baseColor > catalog', () => {
		// baseColor (the manifest color in Explore) beats the catalog default…
		expect(resolveLayerStyle('region', '#abcdef', DEFAULT_PREFS).color).toBe('#abcdef');
		// …but an explicit override beats baseColor.
		expect(
			resolveLayerStyle('region', '#abcdef', prefs({ region: { color: '#111111' } })).color
		).toBe('#111111');
	});

	it('falls back gracefully for a slug not in the catalog', () => {
		const s = resolveLayerStyle('mystery', '#020202', DEFAULT_PREFS);
		expect(s).toEqual({ color: '#020202', size: 2, opacity: 1 });
	});
});

// Guards the "tooltip is one catalog edit" invariant: rich layers carry a
// descriptor, no-metadata layers don't, and every descriptor is well-formed —
// so adding/extending one (or a new layer) can't silently break.
describe('tooltip descriptors (extensibility contract)', () => {
	it('rich layers have a tooltip; no-metadata layers are highlight-only', () => {
		const withTooltip = LAYER_CATALOG.filter((e) => e.tooltip)
			.map((e) => e.slug)
			.sort();
		expect(withTooltip).toEqual(['open_space', 'poi', 'pt_stop', 'region'].sort());
		for (const slug of ['grid_cell', 'network', 'sample_point']) {
			expect(CATALOG_BY_SLUG[slug].tooltip).toBeUndefined();
		}
	});

	it('every descriptor has at least one well-formed { key, label } field', () => {
		for (const e of LAYER_CATALOG) {
			if (!e.tooltip) continue;
			expect(e.tooltip.fields.length).toBeGreaterThan(0);
			for (const f of e.tooltip.fields) {
				expect(f.key.length).toBeGreaterThan(0);
				expect(f.label.length).toBeGreaterThan(0);
			}
		}
	});
});

// A choropleth layer's per-feature value IS its metadata, so tooltipFor derives a
// value tooltip even though grid_cell has no STATIC catalog descriptor. This is why
// the population layer shows "Population: 12,345" on hover.
describe('tooltipFor (choropleth value as metadata)', () => {
	it('returns the static catalog tooltip when the slug defines one', () => {
		expect(tooltipFor(manifestLayer('region'))).toBe(CATALOG_BY_SLUG.region.tooltip);
	});

	it('derives a value tooltip for a choropleth layer (grid_cell → Population)', () => {
		const tip = tooltipFor(manifestLayer('grid_cell', 'population_total'));
		expect(tip).not.toBeNull();
		expect(tip!.fields).toHaveLength(1);
		const [f] = tip!.fields;
		expect(f.key).toBe('population_total');
		expect(f.label).toBe('Population');
		// Formats the (possibly fractional) raster value as a rounded count…
		expect(fieldRow(f, { population_total: 12345.6 })).toEqual({
			label: 'Population',
			value: (12346).toLocaleString()
		});
		// …and reads out "No data" for a cell with no observation (row kept, not dropped).
		expect(fieldRow(f, {})).toEqual({ label: 'Population', value: 'No data' });
	});

	it('prettifies an unknown choropleth attribute as the fallback label', () => {
		const tip = tooltipFor(manifestLayer('grid_cell', 'some_density_metric'));
		expect(tip!.fields[0].label).toBe('some density metric');
		expect(attrLabel('population_total')).toBe('Population');
	});

	it('a non-choropleth layer with no static tooltip is highlight-only (null)', () => {
		expect(tooltipFor(manifestLayer('network'))).toBeNull();
		expect(tooltipFor(manifestLayer('sample_point'))).toBeNull();
	});
});

describe('paintLayerIds', () => {
	it('maps each render kind to its deterministic layer ids', () => {
		expect(paintLayerIds('grid_cell', 'fill')).toEqual(['grid_cell:fill', 'grid_cell:outline']);
		expect(paintLayerIds('network', 'line')).toEqual(['network:line']);
		expect(paintLayerIds('poi', 'circle')).toEqual(['poi:circle']);
	});
});

// layerPaint classifies from the value summary the caller passes (the layer's
// `choropleth_stats.percentiles` on the manifest) — transport-agnostic: GeoJsonLayer
// and MvtLayer feed the SAME array, so a big (MVT) grid classifies into real classes
// rather than one flat colour (the Turin regression).
describe('layerPaint choropleth (from a transport-agnostic value summary)', () => {
	const grid = manifestLayer('grid_cell', 'population_total');

	it('classifies a choropleth layer into multiple classes from the value array', () => {
		const percentiles = Array.from({ length: 101 }, (_, i) => i); // 0..100
		const paint = layerPaint(grid, DEFAULT_PREFS, percentiles);
		expect(paint.choropleth).not.toBeNull();
		const color = paint.choropleth!.fill!['fill-color'] as unknown[];
		const step = color[2] as unknown[]; // case(has attr → step(...), no-data)
		expect(step[0]).toBe('step');
		// ['step', input, c0, b1, c1, …] — > 3 entries ⇒ more than one class (real breaks).
		expect(step.length).toBeGreaterThan(3);
	});

	it('a non-choropleth layer has no choropleth paint', () => {
		expect(layerPaint(manifestLayer('region'), DEFAULT_PREFS, []).choropleth).toBeNull();
	});

	it('an empty summary degenerates to a single flat colour (no step), not multi-class', () => {
		const color = layerPaint(grid, DEFAULT_PREFS, []).choropleth!.fill!['fill-color'] as unknown[];
		expect(typeof color[2]).toBe('string'); // single colour, not a step expression
	});
});
