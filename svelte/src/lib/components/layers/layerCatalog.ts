// Static catalog of the map layers, with each layer's default style. This is the
// SINGLE frontend source of per-layer metadata (name, render kind) and defaults
// (color, size, opacity) — it lets the app-level Preferences page render one
// section per layer WITHOUT a project open (a project manifest is only available
// on the Analysis page).
//
// The default COLORS mirror the backend `LAYER_REGISTRY`
// (src/ghsci/spatial/layer_registry.py). Keep them in sync if a layer's registry color
// changes (the registry changes only on release). Sizes/opacities are a frontend
// display concern and live only here.
import { choroplethFillPaint, circlePaint, fillPaint, linePaint } from './paint';
import { paletteRamp } from './palettes';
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
import type { FilterSpecification } from 'maplibre-gl';
import type { ProjectDraftConfig } from '#lib/stores/project.svelte.js';
import { fmt, tooltipTitle, type TooltipDescriptor } from '#lib/components/map/tooltip.js';
import * as m from '#lib/paraglide/messages.js';
import { formatNumber } from '#lib/utils.js';
import type { HoverLayer } from '#lib/components/map/featureHover.svelte.js';

/** The resolved display cutoff for a choropleth layer: show cells whose value is
 *  `> min` (inclusive=false) or `>= min` (inclusive=true). Produced by
 *  `resolveDisplayCutoff`, consumed identically by the data twin (`displayedValues`)
 *  and the render twin (`layerFilter`) — one object, so the two can never drift. */
type DisplayCutoff = { min: number; inclusive: boolean };

interface LayerCatalogEntry {
	slug: string;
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

/** Observation attribute key → human label, shared by the choropleth legend AND the
 *  hover tooltip (single source). */
const ATTR_LABEL: Record<string, () => string> = { population_total: m.map_layer_population };

/** Human label for an observation attribute key (population_total → "Population";
 *  unknown keys → underscores-to-spaces fallback). */
export function attrLabel(attr: string): string {
	return ATTR_LABEL[attr]?.() ?? attr.replace(/_/g, ' ');
}

/** Ordered by z_index (= the layer-panel order). */
export const LAYER_CATALOG: LayerCatalogEntry[] = [
	{
		slug: 'region',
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
	// Population is backed by the grid_cell feature type and rendered as a
	// choropleth, so the fill is near-opaque — a low overlay opacity would wash the
	// colour ramp out. Its tooltip is derived from the choropleth (`tooltipFor`).
	{
		slug: 'grid_cell',
		get name() {
			return m.map_layer_population();
		},
		renderAs: 'fill',
		color: '#6366f1',
		size: 1,
		opacity: 0.85
	},
	{
		slug: 'open_space',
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
		slug: 'network',
		get name() {
			return m.map_layer_network();
		},
		renderAs: 'line',
		color: '#737373',
		size: 1
	},
	{
		slug: 'pt_stop',
		get name() {
			return m.map_layer_pt_stop();
		},
		renderAs: 'circle',
		color: '#f59e0b',
		size: 5,
		opacity: 0.85,
		tooltip: transitStopTooltip(null)
	},
	{
		slug: 'poi',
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
		slug: 'sample_point',
		get name() {
			return m.map_layer_sample_point();
		},
		renderAs: 'circle',
		color: '#b07aa1',
		size: 4,
		opacity: 0.85
	},
	// The satellite composites, one band each (`transport: 'raster'`). They fill the
	// city as a choropleth does, so they take its near-opaque fill.
	{
		slug: 'ndvi_year',
		get name() {
			return m.layer_ndvi_year();
		},
		renderAs: 'fill',
		color: '#16a34a',
		size: 1,
		opacity: 0.85
	},
	{
		slug: 'landsat_hot_season',
		get name() {
			return m.layer_landsat_hot_season();
		},
		renderAs: 'fill',
		color: '#dc2626',
		size: 1,
		opacity: 0.85
	},
	{
		slug: 's2_hot_season',
		get name() {
			return m.map_layer_built_up();
		},
		renderAs: 'fill',
		color: '#78716c',
		size: 1,
		opacity: 0.85
	}
];

/** A transit stop's card under a methodology's coverage gate (`gtfs_coverage_gate`,
 *  null when it has none): its service row states what the frequent-service
 *  indicators count (`fmt.headwayClass`). */
function transitStopTooltip(coverageGate: number | null): TooltipDescriptor {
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
				format: (v, props) => fmt.headwayClass(v, props, coverageGate)
			}
		]
	};
}

export const CATALOG_BY_SLUG: Record<string, LayerCatalogEntry> = Object.fromEntries(
	LAYER_CATALOG.map((e) => [e.slug, e])
);

/** The hover-tooltip descriptor for a manifest layer, or `null` for highlight-only.
 *  Resolution: a layer's STATIC catalog tooltip wins; otherwise a CHOROPLETH layer
 *  gets a derived tooltip showing its per-feature value — the choropleth value IS the
 *  layer's metadata, so e.g. grid cells read out "Population: 12,345" with no per-layer
 *  config (and any future choropleth layer gets one automatically). Cells with no
 *  observation show "No data" rather than dropping the row. Everything else → `null`.
 *  A transit stop under the built methodology's `coverageGate` gets the card that
 *  applies it. */
export function tooltipFor(
	layer: LayerManifestEntry,
	coverageGate: number | null = null
): TooltipDescriptor | null {
	if (layer.type_slug === 'pt_stop' && coverageGate != null)
		return transitStopTooltip(coverageGate);
	const staticTip = CATALOG_BY_SLUG[layer.type_slug]?.tooltip;
	if (staticTip) return staticTip;
	if (layer.choropleth_attribute) {
		return {
			fields: [
				{
					key: layer.choropleth_attribute,
					label: attrLabel(layer.choropleth_attribute),
					format: fmt.count,
					get placeholder() {
						return m.map_tooltip_no_data();
					}
				}
			]
		};
	}
	return null;
}

/** The effective classification for a layer = the global default merged with any
 *  per-layer override (a sparse `{method?, classes?}`). The single resolver shared
 *  by the map paint + the legend so they classify identically. */
function resolveClassification(slug: string, prefs: MapPrefs): Classification {
	return { ...prefs.classification, ...(prefs.layers[slug]?.classification ?? {}) };
}

/** Generic fallbacks for a slug not in the catalog (e.g. a future manifest layer),
 *  so resolution never returns undefined. */
const FALLBACK_SIZE = 2;
const FALLBACK_OPACITY = 1;

/** Merge a layer's sparse override over its catalog default into a full style.
 *
 *  color:   override → caller `baseColor` (the manifest color) → catalog.
 *  size:    override → catalog → generic fallback.
 *  opacity: override → catalog → generic fallback (1 for lines / unknown layers). */
export function resolveLayerStyle(
	slug: string,
	baseColor: string | undefined,
	prefs: MapPrefs
): ResolvedLayerStyle {
	const cat: LayerCatalogEntry | undefined = CATALOG_BY_SLUG[slug];
	const o: LayerStyleOverride = prefs.layers[slug] ?? {};
	return {
		color: o.color ?? baseColor ?? cat?.color ?? '#888888',
		size: o.size ?? cat?.size ?? FALLBACK_SIZE,
		opacity: o.opacity ?? cat?.opacity ?? FALLBACK_OPACITY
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

/** Resolve every MapLibre paint object a layer needs, in one place — the SINGLE
 *  paint-derivation shared by `GeoJsonLayer` and `MvtLayer` (both transports paint
 *  identically; only the source differs). Returns the flat `fill`/`line`/`circle`
 *  paints plus, when the layer declares a `choropleth_attribute`, a `choropleth`
 *  `{ fill, outline }`.
 *
 *  Classification is CLIENT-SIDE: the caller passes the layer's per-feature `values`
 *  (from the loaded GeoJSON) and this builds the scale from them with the layer's
 *  effective classification (method + class count) and palette — the SAME scale the
 *  legend renders. No server breaks: a viz change repaints live with no round-trip.
 *  Reading `prefs` here keeps it reactive at the call site. Lives in layerCatalog
 *  (not paint.ts) so it can use `resolveLayerStyle` without a paint↔catalog cycle. */
/** Classify ALREADY-FILTERED values into the ChoroplethScale the map + legend render.
 *  Filter-BLIND: it neither knows nor applies any display filter — callers pass
 *  `displayedValues(...)`. The single scale implementation, so `layerPaint` (map) and
 *  the legend cannot drift. `null` when the layer is not a choropleth OR the displayed
 *  domain is empty (e.g. a threshold above the max) — the legend then hides and paint
 *  falls back to a flat fill, rather than a misleading 0–0 scale over an empty map. */
export function buildChoroplethScale(
	layer: LayerManifestEntry,
	prefs: MapPrefs,
	values: number[]
): ChoroplethScale | null {
	if (!layer.choropleth_attribute) return null;
	if (values.length === 0) return null;
	const cls = resolveClassification(layer.type_slug, prefs);
	return choroplethScale(values, cls, paletteRamp(prefs.palette, cls.classes));
}

/** The scale a raster layer is painted and keyed with: the unit's fixed ruler when
 *  it has one (NDVI), else the reader's classification of the band's own values.
 *  `null` for a band with no value at all. */
export function rasterScale(
	slug: string,
	unit: string | null | undefined,
	prefs: MapPrefs,
	values: number[]
): ChoroplethScale | null {
	if (values.length === 0) return null;
	const fixed = fixedScaleFor(unit);
	const cls = fixed?.classification ?? resolveClassification(slug, prefs);
	return choroplethScale(values, cls, paletteRamp(prefs.palette, cls.classes), fixed?.domain);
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
			layer.type_slug,
			layer.value_unit,
			prefs,
			displayedValues(percentiles, cutoff)
		),
		transparentBelow: cutoff?.min ?? null
	};
}

/** A raster layer's hover card: its name, and the value under the pointer (`v`). */
export function rasterTooltip(layer: LayerManifestEntry): TooltipDescriptor {
	const unit = layer.value_unit;
	return {
		title: CATALOG_BY_SLUG[layer.type_slug]?.name ?? layer.name,
		fields: [
			{
				key: 'v',
				get label() {
					return layer.choropleth_attribute
						? attrLabel(layer.choropleth_attribute)
						: m.map_tooltip_value();
				},
				format: (value) => formatRasterValue(Number(value), unit)
			}
		]
	};
}

/** A raster's value as the legend and the pointer say it; with no unit, a count
 *  (Population's people per cell). */
export function formatRasterValue(value: number, unit: string | null | undefined): string {
	if (!unit) return fmt.count(value);
	const digits = unit === 'celsius' ? 1 : 2;
	const text = formatNumber(value, {
		minimumFractionDigits: digits,
		maximumFractionDigits: digits
	});
	return unit === 'celsius' ? m.raster_unit_celsius({ value: text }) : text;
}

export function layerPaint(
	layer: LayerManifestEntry,
	prefs: MapPrefs,
	values: number[] = [],
	theme: PaintTheme = 'dark'
) {
	const style = resolveLayerStyle(layer.type_slug, layer.color, prefs);
	const attr = layer.choropleth_attribute;
	const scale = buildChoroplethScale(layer, prefs, values);
	return {
		fill: fillPaint(style, prefs.zoomScaling, theme),
		line: linePaint(style, prefs.zoomScaling, theme),
		circle: circlePaint(style, prefs.zoomScaling, theme),
		choropleth:
			attr && scale
				? choroplethFillPaint(attr, scale, style.opacity, prefs.zoomScaling, theme)
				: null
	};
}

/** Per-layer display-filter policy: given the live project config, the display cutoff
 *  for this attribute (or null = show everything). ADD A FILTERABLE LAYER = add one
 *  entry here; the pipeline (`displayedValues`, `layerFilter`, `buildChoroplethScale`,
 *  `layerPaint`) is untouched. */
type DisplayFilterPolicy = (config: ProjectDraftConfig) => DisplayCutoff | null;

const CHOROPLETH_DISPLAY_FILTERS: Record<string, DisplayFilterPolicy> = {
	population_total: (config) => {
		// Keep empty (0) cells visible by default so the population raster presents a
		// continuous grid. An explicit positive threshold remains an inclusive floor.
		const t = config.population?.threshold;
		if (t?.enabled && t.value != null && t.value > 0) return { min: t.value, inclusive: true };
		return { min: 0, inclusive: true };
	}
};

/** THE single display-rule source: resolve a layer's cutoff from its registered policy
 *  + the live config. Feeds BOTH `displayedValues` (data) and `layerFilter` (render) as
 *  one object, so the two twins cannot drift. A layer with no registered policy (or no
 *  choropleth attribute) → null → unfiltered. */
export function resolveDisplayCutoff(
	layer: LayerManifestEntry,
	config: ProjectDraftConfig
): DisplayCutoff | null {
	const attr = layer.choropleth_attribute;
	if (!attr) return null;
	return CHOROPLETH_DISPLAY_FILTERS[attr]?.(config) ?? null;
}

/** The values a choropleth ACTUALLY shows: raw stats filtered by the resolved cutoff.
 *  Hand its output to `buildChoroplethScale` so hidden cells never skew the breaks.
 *  Pure + GENERIC — no layer, no config, no attribute; just numbers + a cutoff (null =
 *  passthrough). The SAME cutoff object drives `layerFilter`, so the classified domain
 *  and the rendered domain always agree. */
export function displayedValues(values: number[], cutoff: DisplayCutoff | null): number[] {
	if (!cutoff) return values;
	return values.filter((v) => (cutoff.inclusive ? v >= cutoff.min : v > cutoff.min));
}

/** MapLibre `filter` (the render twin) for a choropleth layer given its resolved
 *  display cutoff. Purely a DISPLAY filter — the curated grid, all indicator results,
 *  and the region/neighbourhood aggregates keep every cell. Returns `undefined` (show
 *  every feature) for a non-choropleth layer or a null cutoff. Layer-agnostic: uses the
 *  layer's own `choropleth_attribute`. */
export function layerFilter(
	layer: LayerManifestEntry,
	cutoff: DisplayCutoff | null
): FilterSpecification | undefined {
	const attr = layer.choropleth_attribute;
	if (!attr || !cutoff) return undefined;
	return [cutoff.inclusive ? '>=' : '>', ['get', attr], cutoff.min];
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
 *  MapLibre layer id. A layer with a tooltip is titled by its descriptor or, failing
 *  that, its catalog name; one without highlights only. `coverageGate` is the built
 *  methodology's (`tooltipFor`). A raster layer registers itself (`ValueRasterLayer`). */
export function manifestHoverLayers(
	layers: readonly (LayerManifestEntry & { visible: boolean })[],
	coverageGate: number | null = null
): [string, HoverLayer][] {
	return layers
		.filter((layer) => layer.visible && layer.transport !== 'raster')
		.flatMap((layer) => {
			const descriptor = tooltipFor(layer, coverageGate);
			const name = CATALOG_BY_SLUG[layer.type_slug]?.name ?? '';
			const registration: HoverLayer = {
				tooltip: descriptor
					? { ...descriptor, title: (p) => tooltipTitle(descriptor, p) || name }
					: undefined
			};
			return paintLayerIds(layer.type_slug, layer.render_as as RenderKind).map(
				(id): [string, HoverLayer] => [id, registration]
			);
		});
}

/** The deterministic MapLibre layer id(s) a layer renders as, by render kind. The
 *  SINGLE source for this scheme: `GeoJsonLayer`/`MvtLayer` set these ids on their
 *  paint layers, and the hover controller hit-tests exactly this set. */
export function paintLayerIds(slug: string, renderAs: RenderKind): string[] {
	if (renderAs === 'fill') return [`${slug}:fill`, `${slug}:outline`];
	if (renderAs === 'line') return [`${slug}:line`];
	return [`${slug}:circle`];
}
