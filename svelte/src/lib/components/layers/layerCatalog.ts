// Static catalog of the map layers, with each layer's default style. This is the
// SINGLE frontend source of per-layer metadata (name, render kind) and defaults
// (color, size, opacity) — it lets the app-level Preferences page render one
// section per layer WITHOUT a project open (a project manifest is only available
// on the Analysis page).
//
// The urban-heat inputs are not here: the manifest has their name, unit and colour,
// translated, and as surfaces they need nothing else.
//
// The default COLORS mirror the backend `LAYER_REGISTRY`
// (src/ghsci/spatial/layer_registry.py). Keep them in sync if a layer's registry color
// changes (the registry changes only on release). Sizes/opacities are a frontend
// display concern and live only here.
import { poiColorExpression } from './poiCategories';
import { circlePaint, densityPaint, fillPaint, linePaint } from './paint';
import { mapRamp } from './palettes';
import { scaleOfLayer } from '#lib/colours/index.js';
import {
	choroplethScale,
	fixedScaleFor,
	type Classification,
	type ChoroplethScale
} from '#lib/choropleth/index.js';
import type {
	LayerStyleOverride,
	MapPrefs,
	PaintTheme,
	RenderKind,
	ResolvedLayerStyle
} from './paint';
import type { LayerManifestEntry } from '#lib/api/layers.js';
import type { ProjectDraftConfig } from '#lib/stores/project.svelte.js';
import { fmt, type TooltipDescriptor } from '#lib/components/map/tooltip.js';
import * as m from '#lib/paraglide/messages.js';
import { formatHeadline, formatNumber } from '#lib/utils.js';
import type { HoverLayer } from '#lib/components/map/featureHover.svelte.js';

/** The resolved display cutoff for a choropleth layer: show cells whose value is
 *  `>= min`, as a value raster leaves the codes below it transparent. Produced by
 *  `resolveDisplayCutoff`, and used by `rasterLayerPaint` for both the classes
 *  (`displayedValues`) and the floor left transparent, so the two cannot drift. */
type DisplayCutoff = { min: number };

interface LayerCatalogEntry {
	/** The manifest entry's `id`. */
	id: string;
	name: string;
	renderAs: RenderKind;
	/** Default color (mirrors the backend registry). */
	color: string;
	/** Default size in px — line width / fill-border width / point radius. */
	size: number;
	/** Default alpha. Omitted entries fall back to fully opaque. */
	opacity?: number;
	/** Hover tooltip — PRESENT ⇒ the layer shows a metadata tooltip; ABSENT ⇒
	 *  highlight-only (e.g. grid cells, sample points, network edges have no
	 *  per-feature metadata). To add/extend a tooltip, edit only this. Field `key`s
	 *  must be in the feature's GeoJSON `properties` (the loader's attributes_json). */
	tooltip?: TooltipDescriptor;
}

// Every word below is a getter over a message, read when it is shown, so it follows
// the reader's language; a plain `m.…()` here would freeze the language the module
// loaded in.

/** Open-greenspace public-access codes → human labels. */
const PUB_ACCESS = {
	get OA() {
		return m.map_tooltip_access_public();
	},
	get RA() {
		return m.map_tooltip_access_restricted();
	},
	get XA() {
		return m.map_tooltip_access_excluded();
	}
};

/** Ordered by z_index (= the layer-panel order). */
export const LAYER_CATALOG: LayerCatalogEntry[] = [
	{
		id: 'region',
		get name() {
			return m.map_layer_region();
		},
		renderAs: 'line',
		color: '#0ea5e9',
		size: 2,
		tooltip: {
			get title() {
				return m.map_tooltip_study_region();
			},
			fields: [
				{
					key: 'kind',
					get label() {
						return m.map_tooltip_type();
					}
				},
				{
					key: 'crs',
					get label() {
						return m.map_tooltip_crs();
					}
				},
				{
					key: 'display_name',
					get label() {
						return m.map_tooltip_place();
					}
				}
			]
		}
	},
	// Population is one attribute of the grid, drawn as a value raster: near-opaque, as
	// every surface is (`SURFACE_OPACITY`). Its card is `rasterTooltip`.
	{
		id: 'population',
		get name() {
			return m.map_layer_population();
		},
		renderAs: 'fill',
		color: '#6366f1',
		size: 1,
		opacity: 0.85
	},
	{
		id: 'open_space',
		get name() {
			return m.map_layer_open_space();
		},
		renderAs: 'fill',
		color: '#22c55e',
		size: 1,
		opacity: 0.25,
		tooltip: {
			title: (p) => (p.name as string) || m.map_tooltip_open_space(),
			fields: [
				{
					key: 'function',
					get label() {
						return m.map_tooltip_type();
					}
				},
				{
					key: 'pub_access',
					get label() {
						return m.map_tooltip_access();
					},
					format: fmt.map(PUB_ACCESS)
				},
				{
					key: 'area_ha',
					get label() {
						return m.map_tooltip_area();
					},
					format: fmt.ha
				}
			]
		}
	},
	// Network MVT edges expose only an id → highlight-only.
	{
		id: 'network',
		get name() {
			return m.map_layer_network();
		},
		renderAs: 'line',
		color: '#737373',
		size: 1
	},
	{
		id: 'pt_stop',
		get name() {
			return m.map_layer_pt_stop();
		},
		renderAs: 'circle',
		color: '#f59e0b',
		size: 5,
		opacity: 0.85,
		tooltip: transitStopTooltip()
	},
	{
		id: 'poi',
		get name() {
			return m.map_layer_poi();
		},
		renderAs: 'circle',
		color: '#e15759',
		size: 5,
		opacity: 0.85,
		tooltip: {
			title: (p) => (p.name as string) || m.map_tooltip_point_of_interest(),
			fields: [
				{
					key: 'category_label',
					get label() {
						return m.map_tooltip_category();
					}
				},
				{
					key: 'addr.full',
					get label() {
						return m.map_tooltip_address();
					}
				}
			]
		}
	},
	// Sample points carry only routing-internal indices → highlight-only.
	{
		id: 'sample_point',
		get name() {
			return m.map_layer_sample_point();
		},
		renderAs: 'circle',
		color: '#b07aa1',
		size: 4,
		opacity: 0.85
	},
	{
		id: 'ndvi_year',
		get name() {
			return m.layer_ndvi_year();
		},
		renderAs: 'fill',
		color: '#16a34a',
		size: 1,
		opacity: 0.85
	}
];

/** A transit stop's card: its service row states what the frequent-service
 *  indicators count (`fmt.headwayClass`). */
function transitStopTooltip(): TooltipDescriptor {
	return {
		get title() {
			return m.map_tooltip_transit_stop();
		},
		fields: [
			{
				key: 'stop_id',
				get label() {
					return m.map_tooltip_stop();
				}
			},
			{
				key: 'headway_min',
				get label() {
					return m.map_tooltip_headway();
				},
				format: fmt.minutes
			},
			// Same key, classified — the loader no longer ships a `passes_threshold`
			// boolean, because a cutoff is a view of the headway, not a fact about it.
			{
				key: 'headway_min',
				get label() {
					return m.map_tooltip_service();
				},
				format: fmt.headwayClass
			}
		]
	};
}

export const CATALOG_BY_ID: Record<string, LayerCatalogEntry> = Object.fromEntries(
	LAYER_CATALOG.map((e) => [e.id, e])
);

/** What the app calls a layer: its own word for the ones it names, else the manifest's. */
export const layerDisplayName = (layer: LayerManifestEntry): string =>
	CATALOG_BY_ID[layer.id]?.name ?? layer.name;

/** The hover-tooltip descriptor for a manifest layer, or `null` for highlight-only.
 *  Resolution: the layer's static catalog tooltip, else `null`. A raster layer has its own
 *  (`rasterTooltip`). */
export function tooltipFor(layer: LayerManifestEntry): TooltipDescriptor | null {
	const staticTip = CATALOG_BY_ID[layer.id]?.tooltip;
	if (staticTip) return staticTip;
	return null;
}

/** The effective classification for a layer = the global default merged with any
 *  per-layer override (a sparse `{method?, classes?}`). The single resolver shared
 *  by the map paint + the legend so they classify identically. */
function resolveClassification(id: string, prefs: MapPrefs): Classification {
	return { ...prefs.classification, ...(prefs.layers[id]?.classification ?? {}) };
}

/** Generic fallbacks for a layer not in the catalog, so resolution never returns
 *  undefined. */
const FALLBACK_SIZE = 2;
const FALLBACK_OPACITY = 1;
/** A layer that paints the whole city: near-opaque, as a low opacity would wash its
 *  colour ramp out. */
const SURFACE_OPACITY = 0.85;

/** Merge a layer's sparse override over its catalog default into a full style.
 *
 *  color:   override → caller `baseColor` (the manifest color) → catalog.
 *  size:    override → catalog → generic fallback.
 *  opacity: override → catalog → `SURFACE_OPACITY` for a surface, else fully opaque. */
export function resolveLayerStyle(
	id: string,
	baseColor: string | undefined,
	prefs: MapPrefs,
	surface = false
): ResolvedLayerStyle {
	const cat: LayerCatalogEntry | undefined = CATALOG_BY_ID[id];
	const o: LayerStyleOverride = prefs.layers[id] ?? {};
	return {
		color: o.color ?? baseColor ?? cat?.color ?? '#888888',
		size: o.size ?? cat?.size ?? FALLBACK_SIZE,
		opacity: o.opacity ?? cat?.opacity ?? (surface ? SURFACE_OPACITY : FALLBACK_OPACITY)
	};
}

/** What "size" means for a render kind, and the bounds an editor may offer.
 *
 *  One definition because there are two editors — the Preferences route's wide row
 *  and the layer panel's popover — and a slider that clamps differently from the
 *  one next to it is a bug the user only finds by comparing them. */
export function layerSizeSpec(renderAs: RenderKind): {
	min: number;
	max: number;
	step: number;
	/** What the colour and size actually paint. */
	target: string;
	/** "width" for strokes, "size" for points. */
	unit: string;
} {
	if (renderAs === 'circle') return { min: 1, max: 16, step: 1, target: 'Point', unit: 'size' };
	return {
		min: 0.25,
		max: 8,
		step: 0.25,
		target: renderAs === 'line' ? 'Line' : 'Border',
		unit: 'width'
	};
}

/** Snap a typed size onto the spec's grid, or `null` when it isn't a number. */
export function clampLayerSize(raw: string | number, renderAs: RenderKind): number | null {
	const spec = layerSizeSpec(renderAs);
	const parsed = Number(raw);
	if (!Number.isFinite(parsed)) return null;
	const clamped = Math.max(spec.min, Math.min(spec.max, parsed));
	return Math.round(clamped / spec.step) * spec.step;
}

/** The scale a raster layer is painted and keyed with: the unit's fixed ruler when
 *  it has one (NDVI), else the reader's classification of the band's own values.
 *  `null` for a band with no value at all. */
export function rasterScale(
	id: string,
	unit: string | null | undefined,
	prefs: MapPrefs,
	values: number[]
): ChoroplethScale | null {
	if (values.length === 0) return null;
	const fixed = fixedScaleFor(unit);
	const cls = fixed?.classification ?? resolveClassification(id, prefs);
	return choroplethScale(values, cls, mapRamp(prefs, scaleOfLayer(id), cls.classes), fixed?.domain);
}

/** Percentiles equal to about 6 significant digits are one value: a raster of one
 *  value city-wide carries float32 noise, and that is not a class. Each value in a
 *  run of near-equal ones becomes the run's first. A scale with one value is one
 *  class, which paints every code (the last class runs to the top code). */
export function mergeNoise(values: number[]): number[] {
	const sorted = [...values].sort((a, b) => a - b);
	let first = sorted[0];
	return sorted.map((v) => {
		if (Math.abs(v - first) > 1e-6 * Math.max(Math.abs(v), Math.abs(first))) first = v;
		return first;
	});
}

/** What a raster layer paints: the scale of its TileJSON's `percentiles` once its
 *  display cutoff is applied (filter first, then classify, as every choropleth
 *  does), and that cutoff as the floor left transparent (Population's threshold). */
export function rasterLayerPaint(
	layer: LayerManifestEntry,
	percentiles: number[],
	prefs: MapPrefs,
	config: ProjectDraftConfig
): { scale: ChoroplethScale | null; transparentBelow: number | null } {
	const cutoff = resolveDisplayCutoff(layer, config);
	return {
		scale: rasterScale(
			layer.id,
			layer.value_unit,
			prefs,
			mergeNoise(displayedValues(percentiles, cutoff))
		),
		transparentBelow: cutoff?.min ?? null
	};
}

/** A raster layer's hover card: its name, and the value under the pointer (`v`) beside
 *  what it is counted in. A temperature carries its unit already. */
export function rasterTooltip(layer: LayerManifestEntry): TooltipDescriptor {
	return {
		title: layerDisplayName(layer),
		fields: [
			{
				key: 'v',
				get label() {
					return (layer.value_unit !== 'celsius' && layer.unit_label) || m.map_tooltip_value();
				},
				format: (value) => formatRasterValue(Number(value), layer)
			}
		]
	};
}

/** A raster's value as the legend and the pointer say it: Population is a count; any
 *  other layer without a `value_unit` is a level, written as an indicator's is. From
 *  100 up a level is a grouped whole number (a compact "10.5k" would let two classes
 *  read the same). `digits` overrides the decimals (the legend adds some when
 *  neighbouring class breaks would read the same). */
export function formatRasterValue(
	value: number,
	layer: LayerManifestEntry,
	digits?: number
): string {
	const unit = layer.value_unit;
	if (!unit) {
		if (layer.id === 'population' || Math.abs(value) >= 100) return fmt.count(value);
		return digits === undefined
			? formatHeadline(value, layer.unit_label)
			: formatNumber(value, { minimumFractionDigits: 0, maximumFractionDigits: digits });
	}
	const places = digits ?? (unit === 'celsius' ? 1 : 2);
	const text = formatNumber(value, {
		minimumFractionDigits: places,
		maximumFractionDigits: places
	});
	return unit === 'celsius' ? m.raster_unit_celsius({ value: text }) : text;
}

/** The writer of one legend's numbers: today's decimals, plus up to two more when
 *  neighbouring class breaks that differ would otherwise read the same. Every row of
 *  the legend uses the one it returns. */
export function legendFormatter(
	breaks: number[],
	layer: LayerManifestEntry
): (value: number) => string {
	const sorted = [...new Set(breaks)].sort((a, b) => a - b);
	const base = layer.value_unit === 'celsius' ? 1 : 2;
	// A layer with no unit starts from the headline's own decimals, then 2, 3, 4.
	const tries: (number | undefined)[] = layer.value_unit
		? [base, base + 1, base + 2]
		: [undefined, 2, 3, 4];
	for (const digits of tries) {
		const texts = sorted.map((v) => formatRasterValue(v, layer, digits));
		if (texts.every((t, k) => k === 0 || t !== texts[k - 1]))
			return (v) => formatRasterValue(v, layer, digits);
	}
	const last = tries[tries.length - 1];
	return (v) => formatRasterValue(v, layer, last);
}

/** The MapLibre paints of a vector layer: the single derivation `GeoJsonLayer` and
 *  `MvtLayer` share, as only their source differs. Reading `prefs` here keeps it
 *  reactive at the call site. Lives in layerCatalog (not paint.ts) so it can use
 *  `resolveLayerStyle` without a paint↔catalog cycle. */
export function layerPaint(layer: LayerManifestEntry, prefs: MapPrefs, theme: PaintTheme = 'dark') {
	const style = resolveLayerStyle(layer.id, layer.color, prefs);
	return {
		density: layer.detail_minzoom != null ? densityPaint(style, layer.detail_minzoom) : undefined,
		fill: fillPaint(style, prefs.zoomScaling, theme),
		line: linePaint(style, prefs.zoomScaling, theme),
		circle: {
			...circlePaint(style, prefs.zoomScaling, theme),
			// A layer with categories (the POIs) is coloured by category, not one colour.
			...(layer.categories?.length ? { 'circle-color': poiColorExpression(layer.categories) } : {})
		}
	};
}

/** Per-layer display-filter policy: given the live project config, the display cutoff
 *  for this attribute (or null = show everything). ADD A FILTERABLE LAYER = add one
 *  entry here; the pipeline (`displayedValues`, `rasterLayerPaint`) is untouched. */
type DisplayFilterPolicy = (config: ProjectDraftConfig) => DisplayCutoff | null;

const CHOROPLETH_DISPLAY_FILTERS: Record<string, DisplayFilterPolicy> = {
	population_total: (config) => {
		// Keep empty (0) cells visible by default so the population raster presents a
		// continuous grid. An explicit positive threshold remains an inclusive floor.
		const t = config.population?.threshold;
		if (t?.enabled && t.value != null && t.value > 0) return { min: t.value };
		return { min: 0 };
	}
};

/** THE single display-rule source: resolve a layer's cutoff from its registered policy
 *  + the live config. A layer with no registered policy (or no choropleth attribute) →
 *  null → unfiltered. */
export function resolveDisplayCutoff(
	layer: LayerManifestEntry,
	config: ProjectDraftConfig
): DisplayCutoff | null {
	const attr = layer.choropleth_attribute;
	if (!attr) return null;
	return CHOROPLETH_DISPLAY_FILTERS[attr]?.(config) ?? null;
}

/** The values a choropleth ACTUALLY shows: raw stats filtered by the resolved cutoff.
 *  Classify its output, so hidden cells never skew the breaks. Pure + GENERIC — no
 *  layer, no config, no attribute; just numbers + a cutoff (null = passthrough). */
export function displayedValues(values: number[], cutoff: DisplayCutoff | null): number[] {
	if (!cutoff) return values;
	return values.filter((v) => v >= cutoff.min);
}

/** The tile-URL template(s) for a tiled layer — ONE list, never a `url` + `tiles` pair.
 *
 *  MapLibre resolves a source's TileJSON with `extend(tileJSON, options)` and the comment
 *  in its own code says it: "explicit source options take precedence over TileJSON". So a
 *  source given BOTH `url: pmtiles://…` and `tiles: []` ends up with the empty array —
 *  `urls[(x + y) % 0]` is `urls[NaN]`, and every tile load dies on `undefined.replace`
 *  before a single request is made. Building the template here keeps one code path and
 *  makes the explicit option the correct one.
 *
 *  The PMTiles form is the protocol's own: `pmtiles://<archive-url>/{z}/{x}/{y}`, which is
 *  exactly what its TileJSON would have returned. The archive URL already carries `?v=`,
 *  so the coordinates land after the query string — the protocol's greedy
 *  `pmtiles://(.+)/(\d+)/(\d+)/(\d+)` splits that correctly.
 *
 *  In this mode the archive's zoom range is NOT discovered from TileJSON, which is why
 *  `maxzoom` must come from the manifest — see `sourceZoomRange`. */
export function tileSourceUrls(
	layer: LayerManifestEntry,
	origin: string,
	version: string | null
): string[] {
	if (layer.pmtiles_url) return [`pmtiles://${origin}${layer.pmtiles_url}/{z}/{x}/{y}`];
	if (!layer.tile_url_template) return [];
	const search = version ? `?${new URLSearchParams({ v: version })}` : '';
	return [origin + layer.tile_url_template + search];
}

/** The zoom range to declare on a tiled source — taken from the MANIFEST, never a
 *  constant. A PMTiles archive only contains the zooms tippecanoe built (z14 today),
 *  and a source that claims a deeper ceiling makes MapLibre request tiles the archive
 *  does not have: the layer DISAPPEARS on zoom-in instead of overzooming its deepest
 *  available zoom. `undefined` leaves MapLibre's own default in place, which is only
 *  correct when the server declined to state a maximum. */
export function sourceZoomRange(layer: LayerManifestEntry): {
	minzoom: number | undefined;
	maxzoom: number | undefined;
} {
	return { minzoom: layer.minzoom ?? undefined, maxzoom: layer.maxzoom ?? undefined };
}

/** The hover registrations (`MapHover`) for the visible vector manifest layers, by
 *  MapLibre layer id. One without a tooltip highlights only. A raster layer registers
 *  itself (`ValueRasterLayer`). */
export function manifestHoverLayers(
	layers: readonly (LayerManifestEntry & { visible: boolean })[]
): [string, HoverLayer][] {
	return layers
		.filter((layer) => layer.visible && layer.transport !== 'raster')
		.flatMap((layer) => {
			const registration: HoverLayer = { tooltip: tooltipFor(layer) ?? undefined };
			return paintLayerIds(layer.id, layer.render_as as RenderKind).map(
				(id): [string, HoverLayer] => [id, registration]
			);
		});
}

/** The deterministic MapLibre layer id(s) a layer renders as, by render kind. The
 *  SINGLE source for this scheme: `GeoJsonLayer`/`MvtLayer` set these ids on their
 *  paint layers, and the hover controller hit-tests exactly this set. */
export function paintLayerIds(id: string, renderAs: RenderKind): string[] {
	if (renderAs === 'fill') return [`${id}:fill`, `${id}:outline`];
	if (renderAs === 'line') return [`${id}:line`];
	return [`${id}:circle`];
}
