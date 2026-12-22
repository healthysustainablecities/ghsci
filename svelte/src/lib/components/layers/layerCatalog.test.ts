import { afterEach, describe, expect, it } from 'vitest';
import { DEFAULT_PREFS, type MapPrefs } from './paint';
import {
	formatRasterValue,
	mergeNoise,
	rasterLayerPaint,
	rasterScale,
	rasterTooltip,
	CATALOG_BY_ID,
	LAYER_CATALOG,
	displayedValues,
	manifestHoverLayers,
	paintLayerIds,
	resolveDisplayCutoff,
	resolveLayerStyle,
	sourceZoomRange,
	tileSourceUrls,
	tooltipFor
} from './layerCatalog';
import { classRunStops, codeOf, type RasterTileJson } from '#lib/map/valueRaster.js';
import { fmt, tooltipRows, tooltipTitle } from '#lib/components/map/tooltip.js';
import { getLocale, overwriteGetLocale } from '#lib/paraglide/runtime.js';
import { scaleColours, STUDY_AREA } from '#lib/colours/index.js';
import type { LayerManifestEntry } from '#lib/api/layers.js';
import { defaultProjectDraft } from '#lib/stores/project/defaults.js';
import type { ThresholdCfg } from '#lib/stores/project/types.js';

const prefs = (layers: MapPrefs['layers'] = {}): MapPrefs => ({ ...DEFAULT_PREFS, layers });

/** A full valid draft config with an optional population threshold set. */
const cfg = (threshold?: ThresholdCfg) => ({
	...defaultProjectDraft(),
	population: threshold ? { threshold } : undefined
});

/** Minimal manifest entry for tooltipFor tests (only id + choropleth_attribute
 *  matter). Classification is client-side now, so the entry just flags the attribute. */
const manifestLayer = (
	id: string,
	choroplethAttribute: string | null = null
): LayerManifestEntry => ({
	id,
	type_slug: id,
	name: id,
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
	tile_url_template: null
});

const raster = (more: Partial<LayerManifestEntry>): LayerManifestEntry => ({
	...manifestLayer('heat_x'),
	...more
});

describe('LAYER_CATALOG', () => {
	it('covers the layers the app names itself; the heat inputs come from the manifest', () => {
		expect(Object.keys(CATALOG_BY_ID).sort()).toEqual(
			[
				'population',
				'network',
				'open_space',
				'poi',
				'pt_stop',
				'region',
				'sample_point',
				'ndvi_year'
			].sort()
		);
	});

	it('rules NDVI the same in every city and the other bands by their own values', () => {
		const ndvi = rasterScale('ndvi_year', 'ndvi', prefs(), [0.31, 0.32, 0.33]);
		expect(ndvi?.breaks.map((b) => Number(b.toFixed(6)))).toEqual([0.2, 0.4, 0.6, 0.8]);
		expect([ndvi?.min, ndvi?.max]).toEqual([0, 1]);
		const heat = rasterScale('heat_lst', 'celsius', prefs(), [20, 25, 30, 35, 40]);
		expect([heat?.min, heat?.max]).toEqual([20, 40]);
		expect(ndvi?.colors).toEqual(scaleColours('vegetation', 5));
		expect(heat?.colors.at(-1)).toBe(scaleColours('heat', 5).at(-1));
		// a band with no value has nothing to key, fixed ruler or not
		expect(rasterScale('heat_ndbi', 'index', prefs(), [])).toBeNull();
		expect(rasterScale('ndvi_year', 'ndvi', prefs(), [])).toBeNull();
	});

	it('says a value in its unit', () => {
		expect(formatRasterValue(0.4239, raster({ value_unit: 'ndvi' }))).toBe('0.42');
		expect(formatRasterValue(31.46, raster({ value_unit: 'celsius' }))).toBe('31.5 °C');
		expect(formatRasterValue(1234.4, manifestLayer('population'))).toBe('1,234');
		// The heat index's grid inputs are levels, not counts: one city's can differ by
		// less than a whole number.
		const level = (value: number, unit_label: string) =>
			formatRasterValue(value, raster({ unit_label }));
		expect(level(5, 'rank (1 to 17)')).toBe('5');
		expect(level(23.44, '% of people')).toBe('23.4');
		expect(level(24.51, 'children per 100')).toBe('24.5');
		expect(level(845.2, 'people per km²')).toBe('845');
		// Neighbouring classes stay apart above 1,000: no "10.5k" for both.
		expect(level(10512, 'people per km²')).toBe('10,512');
		expect(level(10548, 'people per km²')).toBe('10,548');
	});

	it("paints Population's raster above its threshold, classed on what shows", () => {
		const grid = manifestLayer('population', 'population_total');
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
		expect(tooltipTitle(card, { v: 0.4239 })).toBe(CATALOG_BY_ID.ndvi_year.name);
		expect(tooltipRows(card, { v: 0.4239 })).toEqual([{ label: 'Value', value: '0.42' }]);
		const grid = rasterTooltip(manifestLayer('population', 'population_total'));
		expect(tooltipRows(grid, { v: 1234.4 })).toEqual([{ label: 'Value', value: '1,234' }]);
	});

	it('names the unit once, beside the number', () => {
		const child = {
			...manifestLayer('heat_child_dependency', 'cdr'),
			name: 'Child dependency',
			unit_label: 'children per 100'
		};
		expect(tooltipTitle(rasterTooltip(child), { v: 24.51 })).toBe('Child dependency');
		expect(tooltipRows(rasterTooltip(child), { v: 24.51 })).toEqual([
			{ label: 'children per 100', value: '24.5' }
		]);
		// A temperature carries its unit already.
		const lst = raster({ value_unit: 'celsius', unit_label: '°C' });
		expect(tooltipRows(rasterTooltip(lst), { v: 31.46 })).toEqual([
			{ label: 'Value', value: '31.5 °C' }
		]);
	});

	it('names the population layer Population', () => {
		expect(CATALOG_BY_ID.population.id).toBe('population');
		expect(CATALOG_BY_ID.population.name).toBe('Population');
	});

	it('fill and circle layers have a default opacity; line layers fall back to fully opaque', () => {
		for (const e of LAYER_CATALOG) {
			if (e.renderAs === 'line') expect(e.opacity).toBeUndefined();
			else expect(typeof e.opacity).toBe('number');
		}
	});
});

describe('resolveLayerStyle', () => {
	it('draws the study area in its own blue where no layer is loaded', () => {
		const s = resolveLayerStyle('region', undefined, DEFAULT_PREFS);
		expect(s).toEqual({ color: STUDY_AREA, size: 2, opacity: 1 }); // line ⇒ fallback opacity 1
	});

	it('takes catalog size + opacity for fill/circle layers', () => {
		expect(resolveLayerStyle('population', '#6366f1', DEFAULT_PREFS)).toEqual({
			color: '#6366f1',
			size: 1,
			opacity: 0.85 // choropleth fill is near-opaque (a low overlay opacity washes the ramp out)
		});
		expect(resolveLayerStyle('poi', '#e15759', DEFAULT_PREFS)).toEqual({
			color: '#e15759',
			size: 5,
			opacity: 0.85
		});
	});

	it('lets each override key win independently', () => {
		const s = resolveLayerStyle('poi', '#e15759', prefs({ poi: { size: 9 } }));
		expect(s.size).toBe(9); // overridden
		expect(s.color).toBe('#e15759'); // the layer's own
		expect(s.opacity).toBe(0.85); // catalog default
	});

	it('takes the colour the reader chose, else the one the layer comes with', () => {
		// The server's colour, not a copy here: a layer without one is grey.
		expect(resolveLayerStyle('poi', undefined, DEFAULT_PREFS).color).toBe('#888888');
		expect(resolveLayerStyle('region', '#abcdef', DEFAULT_PREFS).color).toBe('#abcdef');
		expect(
			resolveLayerStyle('region', '#abcdef', prefs({ region: { color: '#111111' } })).color
		).toBe('#111111');
	});

	it('falls back gracefully for a layer not in the catalog', () => {
		const s = resolveLayerStyle('mystery', '#020202', DEFAULT_PREFS);
		expect(s).toEqual({ color: '#020202', size: 2, opacity: 1 });
		// One that paints the whole city is near-opaque, as Population is.
		expect(resolveLayerStyle('heat_lst', '#020202', DEFAULT_PREFS, true).opacity).toBe(0.85);
	});
});

// Guards the "tooltip is one catalog edit" invariant: rich layers carry a
// descriptor, no-metadata layers don't, and every descriptor is well-formed —
// so adding/extending one (or a new layer) can't silently break.
describe('tooltip descriptors (extensibility contract)', () => {
	it('rich layers have a tooltip; no-metadata layers are highlight-only', () => {
		const withTooltip = LAYER_CATALOG.filter((e) => e.tooltip)
			.map((e) => e.id)
			.sort();
		expect(withTooltip).toEqual(['open_space', 'poi', 'pt_stop', 'region'].sort());
		for (const slug of ['population', 'network', 'sample_point']) {
			expect(CATALOG_BY_ID[slug].tooltip).toBeUndefined();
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
// value tooltip even though Population has no STATIC catalog descriptor. This is why
// the population layer shows "Population: 12,345" on hover.
describe('tooltipFor', () => {
	it('returns the static catalog tooltip when the layer defines one', () => {
		expect(tooltipFor(manifestLayer('region'))).toBe(CATALOG_BY_ID.region.tooltip);
	});

	it('a layer with no static tooltip is highlight-only (null)', () => {
		expect(tooltipFor(manifestLayer('network'))).toBeNull();
		expect(tooltipFor(manifestLayer('sample_point'))).toBeNull();
	});
});

describe('paintLayerIds', () => {
	it('maps each render kind to its deterministic layer ids', () => {
		expect(paintLayerIds('population', 'fill')).toEqual(['population:fill', 'population:outline']);
		expect(paintLayerIds('network', 'line')).toEqual(['network:line']);
		expect(paintLayerIds('poi', 'circle')).toEqual(['poi:circle']);
	});
});

describe('resolveDisplayCutoff (per-layer policy → cutoff)', () => {
	const grid = manifestLayer('population', 'population_total');

	it('population default includes empty (0) cells', () => {
		expect(resolveDisplayCutoff(grid, cfg())).toEqual({ min: 0 });
	});

	it('an enabled threshold > 0 becomes the floor', () => {
		const c = cfg({ enabled: true, value: 50 } as ThresholdCfg);
		expect(resolveDisplayCutoff(grid, c)).toEqual({ min: 50 });
	});

	it('a threshold of 0 keeps empty cells visible', () => {
		const c = cfg({ enabled: true, value: 0 } as ThresholdCfg);
		expect(resolveDisplayCutoff(grid, c)).toEqual({ min: 0 });
	});

	it('a choropleth attribute with no registered policy → null (unfiltered)', () => {
		expect(
			resolveDisplayCutoff(manifestLayer('population', 'some_other_metric'), cfg())
		).toBeNull();
	});

	it('a non-choropleth layer → null', () => {
		expect(resolveDisplayCutoff(manifestLayer('region'), cfg())).toBeNull();
	});
});

describe('displayedValues (generic filter stage — layer/config-blind)', () => {
	it('null cutoff passes every value through (unregistered layers unchanged)', () => {
		expect(displayedValues([0, 1, 2, 3], null)).toEqual([0, 1, 2, 3]);
	});

	it('a cutoff keeps the floor and drops below it', () => {
		expect(displayedValues([10, 50, 120], { min: 50 })).toEqual([50, 120]);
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

	it('titles a tooltip by its descriptor; highlight-only has none', () => {
		const [[, poi]] = manifestHoverLayers([
			shown({ ...manifestLayer('poi'), render_as: 'circle' })
		]);
		expect(tooltipTitle(poi.tooltip!, { name: 'Café' })).toBe('Café');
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
		const openSpace = CATALOG_BY_ID.open_space;
		expect(openSpace.name).toBe('Espacios abiertos');
		expect(tooltipTitle(openSpace.tooltip!, {})).toBe('Espacio abierto');
		expect(tooltipRows(openSpace.tooltip!, { pub_access: 'OA', area_ha: 1.25 })).toEqual([
			{ label: 'Acceso', value: 'Público' },
			{ label: 'Superficie', value: fmt.ha(1.25) }
		]);
		expect(fmt.ha(1.25)).toMatch(/^1,3\s?ha$/);
		expect(fmt.headwayClass(8)).toBe('Frecuente (≤20 min)');
		expect(tooltipTitle(CATALOG_BY_ID.pt_stop.tooltip!, {})).toBe('Parada de transporte público');
	});
});

describe('float noise in a raster scale', () => {
	it('merges percentiles equal to about 6 significant digits, and no others', () => {
		expect(mergeNoise([30.447429656982422, 30.44742774963379])).toEqual([
			30.44742774963379, 30.44742774963379
		]);
		expect(mergeNoise([1, 1.0001, 5])).toEqual([1, 1.0001, 5]);
	});

	it('paints one class that reaches both ends of the noise', () => {
		const grid = { ...manifestLayer('heat_vulnerable_pct', 'popv_pct'), unit_label: '% of people' };
		const { scale } = rasterLayerPaint(
			grid,
			[30.44742774963379, 30.447429656982422],
			prefs(),
			cfg()
		);
		expect(scale?.colors).toHaveLength(1);
		expect(scale?.breaks).toEqual([]);
		// Every pixel is painted: the codes of values a hair either side of the noise,
		// and the top code, all take the one colour.
		const tj = { vmin: 30.44, step: 1e-6 } as RasterTileJson;
		const stops = (classRunStops(scale!, tj) as unknown[]).slice(3);
		const colourAt = (code: number) => {
			let colour: unknown;
			for (let k = 0; k < stops.length; k += 2)
				if ((stops[k] as number) <= code) colour = stops[k + 1];
			return colour;
		};
		for (const value of [30.4474, 30.44742774963379, 30.447429656982422, 30.4475])
			expect(colourAt(codeOf(value, tj))).toBe(scale!.colors[0]);
	});
});
