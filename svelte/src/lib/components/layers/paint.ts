// Shared MapLibre paint builders for Explore layers.
//
// Two jobs:
//   1. Zoom-responsive geometry — line widths and circle radii grow with the map
//      zoom via a MapLibre `interpolate`/`exponential` expression (the same
//      technique basemaps use for road widths), so features stay legible from
//      city-wide to street level instead of being a hairline at every zoom.
//   2. The SINGLE seam both `GeoJsonLayer` and `MvtLayer` build their paint from.
//      The per-render-kind paint logic used to be copy-pasted between them; it now
//      lives here once.
//
// Pure module (no Svelte runtime): unit-tested directly and importable anywhere.
import type {
	CircleLayerSpecification,
	ExpressionSpecification,
	FillLayerSpecification,
	LineLayerSpecification
} from 'maplibre-gl';

import { DEFAULT_CLASSIFICATION } from '#lib/choropleth/index.js';
import type { ChoroplethScale, Classification } from '#lib/choropleth/index.js';

/** How a layer is drawn — picks which paint builder applies. */
export type RenderKind = 'line' | 'fill' | 'circle';

/** A per-layer style override. SPARSE: only the keys the user changed are present;
 *  everything else falls back to the layer's catalog default (see `layerCatalog`).
 *  `size` is the one dimension knob — line width, fill-border width, or point
 *  radius depending on the layer's render kind. `opacity` applies to every render
 *  kind. `classification` (method + class count) applies to
 *  a choropleth layer; absent keys fall back to the global default classification. */
export interface LayerStyleOverride {
	color?: string;
	size?: number;
	opacity?: number;
	classification?: Partial<Classification>;
}

/** A fully-resolved layer style (override merged over catalog defaults) — what the
 *  paint builders consume. Every field is present. */
export interface ResolvedLayerStyle {
	color: string;
	size: number;
	opacity: number;
}

/** App-level map display preferences.
 *
 *  This is app/device UI state persisted to localStorage — NOT project config.
 *  The reactive store wrapper lives in `#lib/stores/preferences.svelte.js`; the SHAPE
 *  and DEFAULTS live here, next to the pure builders that consume them, so this
 *  module stays self-contained and testable. `zoomScaling` is global (a behavior);
 *  everything else is per-layer (`layers`, keyed by stable `type_slug`, sparse). */
export interface MapPrefs {
	/** When true (default) sizes grow with zoom around the pixel value; when false
	 *  they are exactly the pixel value at every zoom. */
	zoomScaling: boolean;
	/** The choropleth colour palette id (see `palettes.ts`). Applies to every
	 *  choropleth — Explore map + legend, Results map + legend + histogram bars. */
	palette: string;
	/** Global default choropleth classification (method + class count), applied to
	 *  every choropleth unless a per-layer override narrows it. Frontend-owned viz
	 *  state — the data layer never classifies. */
	classification: Classification;
	/** Per-layer style overrides keyed by `type_slug`. A missing slug (or key) means
	 *  "use the catalog default". */
	layers: Record<string, LayerStyleOverride>;
}

export const DEFAULT_PREFS: MapPrefs = {
	zoomScaling: true,
	palette: 'viridis',
	classification: DEFAULT_CLASSIFICATION,
	layers: {}
};

/** A zoom→ratio growth curve as `[zoom, ratio]` pairs, normalized so the ratio is
 *  `1.0` at the reference zoom. Multiplying by a pixel value makes that pixel value
 *  the width AT the reference zoom, growing/shrinking around it with zoom.
 *
 *  Interpolation is LINEAR (not exponential): an exponential curve is convex and
 *  barely moves through the mid-zoom range where you actually browse a city, so
 *  geometry looks "stuck". Linear gives an even, perceptible change at every zoom
 *  step — zoom out and features clearly shrink, zoom in and they clearly grow. The
 *  stops span a wide range (≈8× from z6 to z18) so the effect is obvious. */
type ZoomShape = readonly (readonly [number, number])[];

/** Growth shape for stroked widths (lines + fill outlines), `1.0` at z14. */
export const STROKE_SHAPE: ZoomShape = [
	[6, 0.25],
	[10, 0.5],
	[14, 1],
	[18, 2]
];

/** Growth shape for point radii, `1.0` at z14. Tuned so a default-size point is
 *  ~1px at z10 (0.2 × default pointSize 5) — points shrink aggressively as you zoom
 *  out — and a touch larger than strokes at high zoom so markers stay tappable.
 *  Every point layer (poi, pt_stop, sample_point) derives its radius from THIS one
 *  shape via `circlePaint`, so they all scale identically. */
export const CIRCLE_SHAPE: ZoomShape = [
	[6, 0.1],
	[10, 0.2],
	[14, 1],
	[18, 2.2]
];

/** Build a MapLibre size value (in pixels) from a growth shape.
 *
 *  `zoomScaling` false → the flat pixel value at every zoom (predictable, exact).
 *  `zoomScaling` true → an `["interpolate", ["linear"], ["zoom"], …]` expression
 *  whose output equals `px` at the reference zoom and scales linearly around it.
 *  Each ratio is multiplied by `px` IN JS (not via a MapLibre `["*", …]` wrapper)
 *  so the result stays a clean, diffable literal that svelte-maplibre-gl's RawLayer
 *  applies cleanly via `setPaintProperty`. */
export function zoomWidth(
	shape: ZoomShape,
	px: number,
	zoomScaling: boolean
): number | ExpressionSpecification {
	if (!zoomScaling) return px;
	const pairs: number[] = [];
	for (const [zoom, ratio] of shape) {
		pairs.push(zoom, ratio * px);
	}
	const expr: unknown[] = ['interpolate', ['linear'], ['zoom'], ...pairs];
	return expr as ExpressionSpecification;
}

/** Hover-highlight styling. A hovered feature "lifts" via NON-zoom paint only —
 *  fills brighten, lines + fill-outlines recolor to a high-contrast accent, points
 *  become fully opaque and gain a contrasting halo. We deliberately DON'T touch the
 *  zoom-scaled width/radius: MapLibre requires a `["zoom"]` interpolation to be the
 *  top-level value of its property, so feature-state cannot be folded into it.
 *  Driven by `feature-state.hover`, which `featureHover` toggles per feature. */
export const HOVER = {
	/** Added to fill opacity when hovered (clamped to 1). */
	opacityBoost: 0.3,
	haloWidth: 2
} as const;

/** The app theme a map is being painted for. Every builder takes it as an
 *  argument rather than reading the theme store: this module is pure (no Svelte
 *  runtime), so its unit tests run in the node project and a store import would
 *  pin `resolved` to a constant there. */
export type PaintTheme = 'light' | 'dark';

/** Accent for hovered lines + fill outlines — near-black on the light basemap,
 *  near-white on the dark one, so the "lift" reads on either canvas. */
export const HOVER_ACCENT: Record<PaintTheme, string> = {
	light: '#0f172a',
	dark: '#f8fafc'
};

/** Casing around a hovered point so it reads above its neighbours. */
export const HOVER_HALO: Record<PaintTheme, string> = {
	light: '#0f172a',
	dark: '#ffffff'
};

/** Hairline seam between choropleth cells: a faint light seam on the dark
 *  basemap, a faint dark one on the light basemap. */
export const CHOROPLETH_SEAM: Record<PaintTheme, string> = {
	light: 'rgba(15,23,42,0.35)',
	dark: 'rgba(255,255,255,0.35)'
};

/** Wrap a paint value in a `feature-state.hover` switch: `hot` when hovered, `base`
 *  otherwise. Pure literal so svelte-maplibre-gl's RawLayer diffs + `setPaintProperty`
 *  it cleanly; zero cost when nothing is hovered. NON-zoom values ONLY (colors,
 *  opacities) — never wrap a `["zoom"]` interpolation, which MapLibre requires to be
 *  the top-level property value. */
export function hoverCase<T>(base: T, hot: T): ExpressionSpecification {
	return [
		'case',
		['boolean', ['feature-state', 'hover'], false],
		hot,
		base
	] as unknown as ExpressionSpecification;
}

/** Paint for a polygon `fill` layer: the fill plus its thin outline (its own
 *  LineLayer in both transports). Hover brightens the fill + recolors the outline;
 *  the outline width stays the (top-level) zoom interpolation. */
export function fillPaint(
	style: ResolvedLayerStyle,
	zoomScaling: boolean,
	theme: PaintTheme = 'dark'
): { fill: FillLayerSpecification['paint']; outline: LineLayerSpecification['paint'] } {
	return {
		fill: {
			'fill-color': style.color,
			'fill-opacity': hoverCase(style.opacity, Math.min(1, style.opacity + HOVER.opacityBoost))
		},
		outline: {
			'line-color': hoverCase(style.color, HOVER_ACCENT[theme]),
			'line-width': zoomWidth(STROKE_SHAPE, style.size, zoomScaling)
		}
	};
}

/** Paint for a stroked `line` layer. Hover recolors it to the accent and brings it
 *  to full opacity; width stays the zoom interpolation, which must be the
 *  top-level property value. */
export function linePaint(
	style: ResolvedLayerStyle,
	zoomScaling: boolean,
	theme: PaintTheme = 'dark'
): LineLayerSpecification['paint'] {
	return {
		'line-color': hoverCase(style.color, HOVER_ACCENT[theme]),
		'line-width': zoomWidth(STROKE_SHAPE, style.size, zoomScaling),
		'line-opacity': hoverCase(style.opacity, 1)
	};
}

// --- Choropleth render adapters (MapLibre) ----------------------------------
//
// A choropleth layer (e.g. grid cells coloured by `population_total`) paints its
// fill/circle from a per-feature value instead of one flat colour, via a classed
// `step` over a `ChoroplethScale`. The scale itself (classification + colour ramp)
// is built by the framework-agnostic `#lib/choropleth/index.js` kit from the per-feature
// values — these builders only translate that scale into MapLibre paint, and the
// SAME scale instance feeds the legend, so the two never drift. The render adapters
// live here (next to the MapLibre paint helpers they depend on); the pure classify +
// scale code lives in `#lib/choropleth/index.js`.

/** Fill for features missing the attribute (no observation) — a faint tint that
 *  reads as "no data", not zero. */
export const NO_DATA_COLOR = 'rgba(15,23,42,0.06)';

/** Where a feature's choropleth value comes from.
 *
 *  `property` — baked into the feature, the input-layer case: the tile or GeoJSON
 *  carries the observation as an attribute.
 *
 *  `state` — attached at runtime via `map.setFeatureState`, the indicator-results
 *  case: geometry ships once as immutable tiles and the selected metric's values
 *  are joined onto it per feature, so switching metric never refetches or re-tiles
 *  geometry. A bare string is shorthand for `property`, so existing callers and
 *  their emitted expressions are unchanged. */
export type ValueRef =
	| { kind: 'property'; key: string }
	| { kind: 'state'; key: string }
	/** No faithful value exists for the features actually on screen, so paint
	 *  every one of them as no-data. Used when the rendered features are
	 *  aggregate BLOCKS while the only values available are per-CELL: below a
	 *  pyramid layer's `native_min_zoom` a block carries one arbitrary member's
	 *  id (`min(id)`, kept so hover resolves), so a feature-state choropleth
	 *  would colour the whole block with one cell's value. That is not a coarse
	 *  reading of the data, it is a different claim about it. */
	| { kind: 'none' };

export const asValueRef = (ref: string | ValueRef): ValueRef =>
	typeof ref === 'string' ? { kind: 'property', key: ref } : ref;

/** The value to classify. */
export const valueOf = (ref: ValueRef): ExpressionSpecification => {
	if (ref.kind === 'none') return 0 as unknown as ExpressionSpecification;
	return (ref.kind === 'property'
		? ['to-number', ['get', ref.key]]
		: ['to-number', ['feature-state', ref.key]]) as unknown as ExpressionSpecification;
};

/** Whether the feature HAS a value at all — the no-data test.
 *
 *  There is no `has` for feature-state; an unset key reads as `null`, so compare
 *  against it directly. This must be tested BEFORE any numeric branch, because
 *  `['to-number', null]` is 0 and a no-data feature would otherwise paint as zero. */
export const presentOf = (ref: ValueRef): ExpressionSpecification => {
	if (ref.kind === 'none') return false as unknown as ExpressionSpecification;
	return (ref.kind === 'property'
		? ['has', ref.key]
		: ['!=', ['feature-state', ref.key], null]) as unknown as ExpressionSpecification;
};

/** The value a hover over `feature` reports, or null for "nothing painted here".
 *
 *  It reads the same place `valueOf` paints from — the tile property for a baked
 *  metric, feature-state otherwise — so the tooltip can never disagree with the
 *  colour under the cursor. Null also covers what the paint does not claim: an
 *  aggregate block (it carries one member's id, so a per-cell value would be
 *  presented as the block's) and values below `hideBelowValue`. */
export function hoverValue(
	feature: { properties?: unknown; state?: unknown } | undefined,
	ref: ValueRef,
	{
		aggregate = false,
		hideBelowValue = null
	}: { aggregate?: boolean; hideBelowValue?: number | null } = {}
): number | null {
	if (!feature || aggregate || ref.kind === 'none') return null;
	const bag = (ref.kind === 'property' ? feature.properties : feature.state) as
		Record<string, unknown> | null | undefined;
	const raw = bag?.[ref.key];
	if (typeof raw !== 'number' || !Number.isFinite(raw)) return null;
	return hideBelowValue != null && raw < hideBelowValue ? null : raw;
}

/** The classed colour expression both choropleth paint builders share: a `step`
 *  over the value mapped to the scale's ramp colours, wrapped in a
 *  `case(present → step, NO_DATA_COLOR)` so features with no value read as "no
 *  data". A degenerate (no-break) scale collapses the `step` to its single colour.
 *  Used for BOTH `fill-color` and `circle-color` so the two transports paint
 *  byte-identical colours from one source. */
export function choroplethColorExpr(
	attribute: string | ValueRef,
	scale: ChoroplethScale
): ExpressionSpecification {
	const ref = asValueRef(attribute);
	let colorExpr: ExpressionSpecification | string;
	if (scale.breaks.length === 0) {
		colorExpr = scale.colors[0];
	} else {
		const step: unknown[] = ['step', valueOf(ref), scale.colors[0]];
		scale.breaks.forEach((b, i) => step.push(b, scale.colors[i + 1]));
		colorExpr = step as ExpressionSpecification;
	}
	return ['case', presentOf(ref), colorExpr, NO_DATA_COLOR] as unknown as ExpressionSpecification;
}

/** Paint for a choropleth fill layer: a `step` over the attribute value (with a
 *  no-data case for features lacking the observation), plus a SUBTLE hairline
 *  outline. The outline is a faint seam — not the layer's solid colour — because a
 *  dense grid (thousands of cells) drawn with a strong border turns into an opaque
 *  mesh that hides the ramp; a faint seam just separates neighbours.
 *  Hover brightens the fill + accents the seam, like the flat fill. */
export function choroplethFillPaint(
	attribute: string | ValueRef,
	scale: ChoroplethScale,
	opacity: number,
	zoomScaling = true,
	theme: PaintTheme = 'dark'
): { fill: FillLayerSpecification['paint']; outline: LineLayerSpecification['paint'] } {
	return {
		fill: {
			'fill-color': choroplethColorExpr(attribute, scale),
			'fill-opacity': hoverCase(opacity, Math.min(1, opacity + HOVER.opacityBoost))
		},
		outline: {
			'line-color': hoverCase(CHOROPLETH_SEAM[theme], HOVER_ACCENT[theme]),
			'line-width': zoomWidth(STROKE_SHAPE, 0.3, zoomScaling)
		}
	};
}

/** Choropleth paint for a POINT layer (sample_point indicator results): the same
 *  classed `step` over the attribute as `choroplethFillPaint`, but on `circle-color`
 *  with a zoom-scaled radius. Lets the Results map render a per-sample-point metric
 *  as graduated dots sharing the SAME scale the grid choropleth + legend + chart use. */
export function choroplethCirclePaint(
	attribute: string | ValueRef,
	scale: ChoroplethScale,
	opacity: number,
	radiusPx = 4,
	zoomScaling = true,
	theme: PaintTheme = 'dark'
): CircleLayerSpecification['paint'] {
	return {
		'circle-color': choroplethColorExpr(attribute, scale),
		'circle-radius': zoomWidth(CIRCLE_SHAPE, radiusPx, zoomScaling),
		'circle-opacity': hoverCase(opacity, 1),
		'circle-stroke-color': HOVER_HALO[theme],
		'circle-stroke-width': hoverCase(0, HOVER.haloWidth)
	};
}

/** Paint for a point `circle` layer. Hover makes it fully opaque + adds a
 *  contrasting halo (the radius stays the zoom interpolation). */
export function circlePaint(
	style: ResolvedLayerStyle,
	zoomScaling: boolean,
	theme: PaintTheme = 'dark'
): CircleLayerSpecification['paint'] {
	return {
		'circle-color': style.color,
		'circle-radius': zoomWidth(CIRCLE_SHAPE, style.size, zoomScaling),
		'circle-opacity': hoverCase(style.opacity, 1),
		'circle-stroke-color': HOVER_HALO[theme],
		'circle-stroke-width': hoverCase(0, HOVER.haloWidth)
	};
}
