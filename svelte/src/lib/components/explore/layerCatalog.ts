// Static catalog of the map layers, with each layer's default style. This is the
// SINGLE frontend source of per-layer metadata (name, render kind) and defaults
// (color, size, opacity) — it lets the app-level Preferences page render one
// section per layer WITHOUT a project open (a project manifest is only available
// inside Explore).
//
// The default COLORS mirror the backend `LAYER_REGISTRY`
// (src/ghsci/api/layer_registry.py). Keep them in sync if a layer's registry color
// changes (the registry changes only on release). Sizes/opacities are a frontend
// display concern and live only here.
import { choroplethFillPaint, circlePaint, fillPaint, linePaint } from './paint';
import { paletteRamp } from './palettes';
import { choroplethScale, type Classification } from '$lib/choropleth';
import type { LayerStyleOverride, MapPrefs, RenderKind, ResolvedLayerStyle } from './paint';
import type { LayerManifestEntry } from '$lib/api/layers';
import type { FilterSpecification } from 'maplibre-gl';
import { fmt, type TooltipDescriptor } from '$lib/components/map/tooltip';

/** A `Threshold` value-object (mirrors the backend `Threshold`). */
export type PopThreshold = { enabled?: boolean; value?: number | null };

export interface LayerCatalogEntry {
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

/** Open-greenspace public-access codes → human labels. */
const PUB_ACCESS = { OA: 'Public', RA: 'Restricted', XA: 'Excluded' };

/** Observation attribute key → human label, shared by the choropleth legend AND the
 *  hover tooltip (single source). */
export const ATTR_LABEL: Record<string, string> = { population_total: 'Population' };

/** Human label for an observation attribute key (population_total → "Population";
 *  unknown keys → underscores-to-spaces fallback). */
export function attrLabel(attr: string): string {
	return ATTR_LABEL[attr] ?? attr.replace(/_/g, ' ');
}

/** Ordered by z_index (= the Explore layer-panel order). */
export const LAYER_CATALOG: LayerCatalogEntry[] = [
	{
		slug: 'region',
		name: 'Region',
		renderAs: 'line',
		color: '#0ea5e9',
		size: 2,
		tooltip: {
			title: 'Study region',
			fields: [
				{ key: 'kind', label: 'Type' },
				{ key: 'crs', label: 'CRS' },
				{ key: 'display_name', label: 'Place' }
			]
		}
	},
	// Population is backed by the grid_cell feature type and rendered as a
	// choropleth, so the fill is near-opaque — a low overlay opacity would wash the
	// colour ramp out. Highlight-only (no tooltip).
	{
		slug: 'grid_cell',
		name: 'Population',
		renderAs: 'fill',
		color: '#6366f1',
		size: 1,
		opacity: 0.85
	},
	{
		slug: 'open_space',
		name: 'Open spaces',
		renderAs: 'fill',
		color: '#22c55e',
		size: 1,
		opacity: 0.25,
		tooltip: {
			title: (p) => (p.name as string) || 'Open space',
			fields: [
				{ key: 'function', label: 'Type' },
				{ key: 'pub_access', label: 'Access', format: fmt.map(PUB_ACCESS) },
				{ key: 'area_ha', label: 'Area', format: fmt.ha }
			]
		}
	},
	// Network MVT edges expose only an id → highlight-only.
	{ slug: 'network', name: 'Street network', renderAs: 'line', color: '#737373', size: 1 },
	{
		slug: 'pt_stop',
		name: 'Transit stops',
		renderAs: 'circle',
		color: '#f59e0b',
		size: 5,
		opacity: 0.85,
		tooltip: {
			title: 'Transit stop',
			fields: [
				{ key: 'stop_id', label: 'Stop' },
				{ key: 'headway_min', label: 'Headway', format: fmt.minutes },
				{ key: 'passes_threshold', label: 'Frequent', format: fmt.check }
			]
		}
	},
	{
		slug: 'poi',
		name: 'Points of interest',
		renderAs: 'circle',
		color: '#e15759',
		size: 5,
		opacity: 0.85,
		tooltip: {
			title: (p) => (p.name as string) || 'Point of interest',
			fields: [
				{ key: 'category_label', label: 'Category' },
				{ key: 'addr.full', label: 'Address' }
			]
		}
	},
	// Sample points carry only routing-internal indices → highlight-only.
	{
		slug: 'sample_point',
		name: 'Sample points',
		renderAs: 'circle',
		color: '#b07aa1',
		size: 4,
		opacity: 0.85
	}
];

export const CATALOG_BY_SLUG: Record<string, LayerCatalogEntry> = Object.fromEntries(
	LAYER_CATALOG.map((e) => [e.slug, e])
);

/** The hover-tooltip descriptor for a manifest layer, or `null` for highlight-only.
 *  Resolution: a layer's STATIC catalog tooltip wins; otherwise a CHOROPLETH layer
 *  gets a derived tooltip showing its per-feature value — the choropleth value IS the
 *  layer's metadata, so e.g. grid cells read out "Population: 12,345" with no per-layer
 *  config (and any future choropleth layer gets one automatically). Cells with no
 *  observation show "No data" rather than dropping the row. Everything else → `null`. */
export function tooltipFor(layer: LayerManifestEntry): TooltipDescriptor | null {
	const staticTip = CATALOG_BY_SLUG[layer.type_slug]?.tooltip;
	if (staticTip) return staticTip;
	if (layer.choropleth_attribute) {
		return {
			fields: [
				{
					key: layer.choropleth_attribute,
					label: attrLabel(layer.choropleth_attribute),
					format: fmt.count,
					placeholder: 'No data'
				}
			]
		};
	}
	return null;
}

/** The effective classification for a layer = the global default merged with any
 *  per-layer override (a sparse `{method?, classes?}`). The single resolver shared
 *  by the map paint + the legend so they classify identically. */
export function resolveClassification(slug: string, prefs: MapPrefs): Classification {
	return { ...prefs.classification, ...(prefs.layers[slug]?.classification ?? {}) };
}

/** Generic fallbacks for a slug not in the catalog (e.g. a future manifest layer),
 *  so resolution never returns undefined. */
const FALLBACK_SIZE = 2;
const FALLBACK_OPACITY = 1;

/** Merge a layer's sparse override over its catalog default into a full style.
 *
 *  color:   override → caller `baseColor` (the manifest color in Explore) → catalog.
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
export function layerPaint(layer: LayerManifestEntry, prefs: MapPrefs, values: number[] = []) {
	const style = resolveLayerStyle(layer.type_slug, layer.color, prefs);
	const attr = layer.choropleth_attribute;
	return {
		fill: fillPaint(style, prefs.zoomScaling),
		line: linePaint(style, prefs.zoomScaling),
		circle: circlePaint(style, prefs.zoomScaling),
		choropleth: attr
			? choroplethFillPaint(
					attr,
					choroplethScale(
						values,
						resolveClassification(layer.type_slug, prefs),
						paletteRamp(prefs.palette, resolveClassification(layer.type_slug, prefs).classes)
					),
					style.opacity,
					prefs.zoomScaling
				)
			: null
	};
}

/** MapLibre `filter` for a layer given the project's population `threshold`: on the
 *  Population choropleth ONLY (`choropleth_attribute === 'population_total'`), hide
 *  cells with fewer than `value` people. Purely a DISPLAY filter — the curated grid,
 *  all indicator results, and the region/neighbourhood aggregates keep every cell.
 *  Returns `undefined` (show every feature) when off or on a non-population layer. */
export function layerFilter(
	layer: LayerManifestEntry,
	threshold?: PopThreshold
): FilterSpecification | undefined {
	if (layer.choropleth_attribute !== 'population_total') return undefined;
	// Explicit threshold set → hide cells below it.
	if (threshold?.enabled && threshold.value != null) {
		return ['>=', ['get', 'population_total'], threshold.value];
	}
	// Default on the population choropleth: hide EMPTY (0-population) cells — they
	// carry nothing to show and clutter coastal/rural extents (e.g. GHSL encodes
	// sea as 0). The curated grid + all indicator results keep every cell; only the
	// map hides them.
	return ['>', ['get', 'population_total'], 0];
}

/** The deterministic MapLibre layer id(s) a layer renders as, by render kind. The
 *  SINGLE source for this scheme: `GeoJsonLayer`/`MvtLayer` set these ids on their
 *  paint layers, and the hover controller hit-tests exactly this set. */
export function paintLayerIds(slug: string, renderAs: RenderKind): string[] {
	if (renderAs === 'fill') return [`${slug}:fill`, `${slug}:outline`];
	if (renderAs === 'line') return [`${slug}:line`];
	return [`${slug}:circle`];
}
