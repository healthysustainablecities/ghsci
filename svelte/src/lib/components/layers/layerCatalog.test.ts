import { afterEach, describe, expect, it } from 'vitest';
import { DEFAULT_PREFS, type MapPrefs } from './paint';
import {
	formatRasterValue,
	rasterLayerPaint,
	rasterScale,
	rasterTooltip,
	CATALOG_BY_SLUG,
	LAYER_CATALOG,
	attrLabel,
	buildChoroplethScale,
	displayedValues,
	layerFilter,
	layerPaint,
	manifestHoverLayers,
	paintLayerIds,
	resolveDisplayCutoff,
	resolveLayerStyle,
	sourceZoomRange,
	tileSourceUrls,
	tooltipFor
} from './layerCatalog';
import { fieldRow, fmt, tooltipRows, tooltipTitle } from '#lib/components/map/tooltip.js';
import { getLocale, overwriteGetLocale } from '#lib/paraglide/runtime.js';
import type { LayerManifestEntry } from '#lib/api/layers.js';
import { defaultProjectDraft } from '#lib/stores/project/defaults.js';
import type { ThresholdCfg } from '#lib/stores/project/types.js';

const prefs = (layers: MapPrefs['layers'] = {}): MapPrefs => ({ ...DEFAULT_PREFS, layers });

/** A full valid draft config with an optional population threshold set. */
const cfg = (threshold?: ThresholdCfg) => ({
	...defaultProjectDraft(),
	population: threshold ? { threshold } : undefined
});

/** Minimal manifest entry for tooltipFor tests (only slug + choropleth_attribute
 *  matter). Classification is client-side now, so the entry just flags the attribute. */
const manifestLayer = (
	slug: string,
	choroplethAttribute: string | null = null
): LayerManifestEntry => ({
	type_slug: slug,
	name: slug,
	role: 'input',
	theme: 'population',
	surface: false,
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
	tile_url_template: null,
	baked_result_sets: {}
});

describe('LAYER_CATALOG', () => {
	it('covers the known layer slugs: seven of features, three satellite composites', () => {
		expect(Object.keys(CATALOG_BY_SLUG).sort()).toEqual(
			[
				'grid_cell',
				'network',
				'open_space',
				'poi',
				'pt_stop',
				'region',
				'sample_point',
				'ndvi_year',
				'landsat_hot_season',
				's2_hot_season'
			].sort()
		);
	});

	it('rules NDVI the same in every city and the other bands by their own values', () => {
		const ndvi = rasterScale('ndvi_year', 'ndvi', prefs(), [0.31, 0.32, 0.33]);
		expect(ndvi?.breaks.map((b) => Number(b.toFixed(6)))).toEqual([0.2, 0.4, 0.6, 0.8]);
		expect([ndvi?.min, ndvi?.max]).toEqual([0, 1]);
		const heat = rasterScale('landsat_hot_season', 'celsius', prefs(), [20, 25, 30, 35, 40]);
		expect([heat?.min, heat?.max]).toEqual([20, 40]);
		// a band with no value has nothing to key, fixed ruler or not
		expect(rasterScale('s2_hot_season', 'index', prefs(), [])).toBeNull();
		expect(rasterScale('ndvi_year', 'ndvi', prefs(), [])).toBeNull();
	});

	it('says a value in its unit', () => {
		expect(formatRasterValue(0.4239, 'ndvi')).toBe('0.42');
		expect(formatRasterValue(31.46, 'celsius')).toBe('31.5 °C');
		expect(formatRasterValue(1234.4, null)).toBe('1,234');
	});

	it("paints Population's raster above its threshold, classed on what shows", () => {
		const grid = manifestLayer('grid_cell', 'population_total');
		const shown = rasterLayerPaint(grid, [0, 0, 5, 10, 20], prefs(), cfg());
		expect(shown.transparentBelow).toBe(0);
		const floored = rasterLayerPaint(
			grid,
			[0, 0, 5, 10, 20],
			prefs(),
			cfg({ enabled: true, value: 6 })
		);
		expect(floored.transparentBelow).toBe(6);
		expect(floored.scale?.min).toBe(10);
		// A composite has no cutoff.
		const ndvi = { ...manifestLayer('ndvi_year'), value_unit: 'ndvi' as const };
		expect(rasterLayerPaint(ndvi, [0.1, 0.5], prefs(), cfg()).transparentBelow).toBeNull();
	});

	it("cards a raster's value under its name, in its unit", () => {
		const ndvi = { ...manifestLayer('ndvi_year'), value_unit: 'ndvi' as const };
		const card = rasterTooltip(ndvi);
		expect(tooltipTitle(card, { v: 0.4239 })).toBe(CATALOG_BY_SLUG.ndvi_year.name);
		expect(tooltipRows(card, { v: 0.4239 })).toEqual([{ label: 'Value', value: '0.42' }]);
		const grid = rasterTooltip(manifestLayer('grid_cell', 'population_total'));
		expect(tooltipRows(grid, { v: 1234.4 })).toEqual([{ label: 'Population', value: '1,234' }]);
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
		// baseColor (the manifest color) beats the catalog default…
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

	it("a transit stop's service row applies the run's coverage gate", () => {
		const stop = { stop_id: 's1', headway_min: 8, service_coverage: 0.4 };
		const service = (gate?: number | null) =>
			tooltipRows(tooltipFor(manifestLayer('pt_stop'), gate)!, stop).at(-1)?.value;
		expect(service(0.8)).toBe('Only on some of the days measured');
		expect(service(null)).toBe('Frequent (≤20 min)');
		expect(service()).toBe('Frequent (≤20 min)');
		const oneDay = { stop_id: 's2', headway_min: 8, coverage_unmeasured: true };
		const card = tooltipFor(manifestLayer('pt_stop'), 0.8)!;
		expect(tooltipRows(card, oneDay).at(-1)?.value).toBe('Not counted: measured on one day');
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

	it('an empty displayed domain yields no choropleth paint (legend hides, flat fill)', () => {
		expect(layerPaint(grid, DEFAULT_PREFS, []).choropleth).toBeNull();
	});
});

// FILTER FIRST, THEN CLASSIFY. The display cutoff is resolved per-layer from a policy
// registry + the live config, and drives BOTH the data twin (`displayedValues`) and the
// render twin (`layerFilter`). The classifier (`buildChoroplethScale`) is filter-blind.
describe('resolveDisplayCutoff (per-layer policy → cutoff)', () => {
	const grid = manifestLayer('grid_cell', 'population_total');

	it('population default includes empty (0) cells', () => {
		expect(resolveDisplayCutoff(grid, cfg())).toEqual({ min: 0, inclusive: true });
	});

	it('an enabled threshold > 0 becomes an inclusive floor', () => {
		const c = cfg({ enabled: true, value: 50 } as ThresholdCfg);
		expect(resolveDisplayCutoff(grid, c)).toEqual({ min: 50, inclusive: true });
	});

	it('a threshold of 0 keeps empty cells visible', () => {
		const c = cfg({ enabled: true, value: 0 } as ThresholdCfg);
		expect(resolveDisplayCutoff(grid, c)).toEqual({ min: 0, inclusive: true });
	});

	it('a choropleth attribute with no registered policy → null (unfiltered)', () => {
		expect(resolveDisplayCutoff(manifestLayer('grid_cell', 'some_other_metric'), cfg())).toBeNull();
	});

	it('a non-choropleth layer → null', () => {
		expect(resolveDisplayCutoff(manifestLayer('region'), cfg())).toBeNull();
	});
});

describe('displayedValues (generic filter stage — layer/config-blind)', () => {
	it('null cutoff passes every value through (unregistered layers unchanged)', () => {
		expect(displayedValues([0, 1, 2, 3], null)).toEqual([0, 1, 2, 3]);
	});

	it('an exclusive cutoff drops values at the floor', () => {
		expect(displayedValues([0, 0, 5, 10], { min: 0, inclusive: false })).toEqual([5, 10]);
	});

	it('an inclusive cutoff keeps the floor and drops below it', () => {
		expect(displayedValues([10, 50, 120], { min: 50, inclusive: true })).toEqual([50, 120]);
	});
});

describe('cutoff-aware classification', () => {
	const grid = manifestLayer('grid_cell', 'population_total');
	const zerosThenPopulated = [0, 0, 0, 0, 0, 0, 10, 50, 120, 300, 554];

	it('the default inclusive cutoff retains the complete non-negative domain', () => {
		const cutoff = resolveDisplayCutoff(grid, cfg());
		const filtered = buildChoroplethScale(
			grid,
			DEFAULT_PREFS,
			displayedValues(zerosThenPopulated, cutoff)
		)!;
		const unfiltered = buildChoroplethScale(grid, DEFAULT_PREFS, zerosThenPopulated)!;
		expect(filtered).toEqual(unfiltered);
		expect(filtered.min).toBe(0);
	});

	it('buildChoroplethScale is filter-BLIND — an empty displayed domain → null', () => {
		expect(buildChoroplethScale(grid, DEFAULT_PREFS, [])).toBeNull();
	});
});

describe('layerFilter + displayedValues agree (one cutoff, two representations)', () => {
	const grid = manifestLayer('grid_cell', 'population_total');

	it('exclusive cutoff → `>` expression, matching the data-side drop', () => {
		expect(layerFilter(grid, { min: 0, inclusive: false })).toEqual([
			'>',
			['get', 'population_total'],
			0
		]);
	});

	it('inclusive cutoff → `>=` expression, matching the data-side floor', () => {
		expect(layerFilter(grid, { min: 50, inclusive: true })).toEqual([
			'>=',
			['get', 'population_total'],
			50
		]);
	});

	it('null cutoff or non-choropleth layer → no filter (show all)', () => {
		expect(layerFilter(grid, null)).toBeUndefined();
		expect(layerFilter(manifestLayer('region'), { min: 0, inclusive: false })).toBeUndefined();
	});
});

describe('sourceZoomRange', () => {
	const tiled = (maxzoom: number | null): LayerManifestEntry => ({
		...manifestLayer('network'),
		transport: 'mvt',
		minzoom: 0,
		maxzoom,
		tile_url_template: '/tiles/{z}/{x}/{y}.mvt'
	});

	it("uses the ARCHIVE's maximum, not a deeper constant", () => {
		// A PMTiles archive built to z14: claiming 22 here is what made the layer
		// disappear above z14 (MapLibre requests tiles the archive does not contain
		// instead of overzooming z14).
		expect(sourceZoomRange(tiled(14)).maxzoom).toBe(14);
	});

	it('passes the dynamic route maximum through unchanged', () => {
		expect(sourceZoomRange(tiled(22)).maxzoom).toBe(22);
	});

	it('substitutes no ceiling when the server states none', () => {
		expect(sourceZoomRange(tiled(null)).maxzoom).toBeUndefined();
	});
});

describe('tileSourceUrls', () => {
	const base = manifestLayer('network');
	const V = 'abc:11111111-2222-3333-4444-555555555555.deadbeefcafe';

	it('returns a PMTiles template, never an empty list beside a url', () => {
		// MapLibre resolves `extend(tileJSON, options)` — explicit options WIN. A
		// source given `url: pmtiles://…` plus `tiles: []` keeps the empty array,
		// and `urls[(x + y) % 0]` is `urls[NaN]` → every tile load dies on
		// `undefined.replace` before one request is made.
		const layer = { ...base, transport: 'mvt', pmtiles_url: '/api/a.pmtiles?v=' + V };
		const urls = tileSourceUrls(layer as LayerManifestEntry, 'http://h', V);
		expect(urls).toEqual([`pmtiles://http://h/api/a.pmtiles?v=${V}/{z}/{x}/{y}`]);
	});

	it('the PMTiles template still splits into archive + z/x/y after a query string', () => {
		const layer = { ...base, transport: 'mvt', pmtiles_url: '/api/a.pmtiles?v=' + V };
		const [tpl] = tileSourceUrls(layer as LayerManifestEntry, 'http://h', V);
		const m = tpl
			.replace('{z}', '3')
			.replace('{x}', '4')
			.replace('{y}', '5')
			.match(/pmtiles:\/\/(.+)\/(\d+)\/(\d+)\/(\d+)/);
		expect(m?.[1]).toBe(`http://h/api/a.pmtiles?v=${V}`);
		expect([m?.[2], m?.[3], m?.[4]]).toEqual(['3', '4', '5']);
	});

	it('falls back to the dynamic route, version-stamped, when no archive exists', () => {
		const layer = { ...base, transport: 'mvt', tile_url_template: '/t/{z}/{x}/{y}.mvt' };
		expect(tileSourceUrls(layer as LayerManifestEntry, 'http://h', V)).toEqual([
			`http://h/t/{z}/{x}/{y}.mvt?v=${encodeURIComponent(V)}`
		]);
	});

	it('never yields an empty list for a layer that has any transport', () => {
		for (const l of [
			{ ...base, pmtiles_url: '/a.pmtiles?v=1' },
			{ ...base, tile_url_template: '/t/{z}/{x}/{y}.mvt' }
		]) {
			expect(tileSourceUrls(l as LayerManifestEntry, 'http://h', null).length).toBe(1);
		}
	});
});

describe('manifestHoverLayers', () => {
	const shown = (layer: LayerManifestEntry, visible = true) => ({ ...layer, visible });

	it("registers every painted layer id of a visible layer, and none of a hidden one's", () => {
		const ids = manifestHoverLayers([
			shown(manifestLayer('open_space')),
			shown(manifestLayer('region'), false)
		]).map(([id]) => id);
		expect(ids).toEqual(['open_space:fill', 'open_space:outline']);
	});

	it('titles a tooltip by its descriptor, else by the catalog name; highlight-only has none', () => {
		const [[, poi]] = manifestHoverLayers([
			shown({ ...manifestLayer('poi'), render_as: 'circle' })
		]);
		expect(tooltipTitle(poi.tooltip!, { name: 'Café' })).toBe('Café');
		const [[, grid]] = manifestHoverLayers([shown(manifestLayer('grid_cell', 'population_total'))]);
		expect(tooltipTitle(grid.tooltip!, {})).toBe('Population');
		const [[, network]] = manifestHoverLayers([
			shown({ ...manifestLayer('network'), render_as: 'line' })
		]);
		expect(network.tooltip).toBeUndefined();
	});

	it('leaves a raster layer out: it registers itself', () => {
		const raster = { ...manifestLayer('ndvi_year'), transport: 'raster' as const };
		expect(manifestHoverLayers([shown(raster)])).toEqual([]);
	});
});

describe("map cards in the reader's language", () => {
	const locale = getLocale;
	afterEach(() => overwriteGetLocale(locale));

	it('reads names, titles, labels, codes, units and bands when shown, not when loaded', () => {
		overwriteGetLocale(() => 'es');
		const openSpace = CATALOG_BY_SLUG.open_space;
		expect(openSpace.name).toBe('Espacios abiertos');
		expect(tooltipTitle(openSpace.tooltip!, {})).toBe('Espacio abierto');
		expect(tooltipRows(openSpace.tooltip!, { pub_access: 'OA', area_ha: 1.25 })).toEqual([
			{ label: 'Acceso', value: 'Público' },
			{ label: 'Superficie', value: fmt.ha(1.25) }
		]);
		expect(fmt.ha(1.25)).toMatch(/^1,3\s?ha$/);
		expect(fmt.headwayClass(8)).toBe('Frecuente (≤20 min)');
		expect(tooltipTitle(CATALOG_BY_SLUG.pt_stop.tooltip!, {})).toBe('Parada de transporte público');
	});
});
