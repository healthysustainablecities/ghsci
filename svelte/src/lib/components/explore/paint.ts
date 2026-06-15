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

/** How a layer is drawn — picks which paint builder applies. */
export type RenderKind = 'line' | 'fill' | 'circle';

/** A per-layer style override. SPARSE: only the keys the user changed are present;
 *  everything else falls back to the layer's catalog default (see `layerCatalog`).
 *  `size` is the one dimension knob — line width, fill-border width, or point
 *  radius depending on the layer's render kind. `opacity` applies to fill & circle
 *  layers (line layers ignore it). */
export interface LayerStyleOverride {
	color?: string;
	size?: number;
	opacity?: number;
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
 *  The reactive store wrapper lives in `$lib/stores/preferences.svelte`; the SHAPE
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
	/** Per-layer style overrides keyed by `type_slug`. A missing slug (or key) means
	 *  "use the catalog default". */
	layers: Record<string, LayerStyleOverride>;
}

export const DEFAULT_PREFS: MapPrefs = {
	zoomScaling: true,
	palette: 'viridis',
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
 *  become fully opaque and gain a white halo. We deliberately DON'T touch the
 *  zoom-scaled width/radius: MapLibre requires a `["zoom"]` interpolation to be the
 *  top-level value of its property, so feature-state cannot be folded into it.
 *  Driven by `feature-state.hover`, which `featureHover` toggles per feature. */
export const HOVER = {
	/** Added to fill opacity when hovered (clamped to 1). */
	opacityBoost: 0.3,
	/** Accent for hovered lines + fill outlines (high-contrast on the light basemap). */
	color: '#0f172a',
	/** White casing around a hovered point so it reads above its neighbours. */
	haloColor: '#ffffff',
	haloWidth: 2
} as const;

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
	zoomScaling: boolean
): { fill: FillLayerSpecification['paint']; outline: LineLayerSpecification['paint'] } {
	return {
		fill: {
			'fill-color': style.color,
			'fill-opacity': hoverCase(style.opacity, Math.min(1, style.opacity + HOVER.opacityBoost))
		},
		outline: {
			'line-color': hoverCase(style.color, HOVER.color),
			'line-width': zoomWidth(STROKE_SHAPE, style.size, zoomScaling)
		}
	};
}

/** Paint for a stroked `line` layer. Hover recolors it to the accent (the width
 *  stays the zoom interpolation, which must be the top-level property value). */
export function linePaint(
	style: ResolvedLayerStyle,
	zoomScaling: boolean
): LineLayerSpecification['paint'] {
	return {
		'line-color': hoverCase(style.color, HOVER.color),
		'line-width': zoomWidth(STROKE_SHAPE, style.size, zoomScaling)
	};
}

// --- Choropleth (data-driven fill) ------------------------------------------
//
// A choropleth layer (e.g. grid cells coloured by `population_total`) paints its
// fill from a per-feature value instead of one flat colour. The SAME computed
// scale (breaks + class colours) drives both the map paint AND the legend, so the
// legend always matches what's drawn — the one source of truth is `choroplethScale`.

/** Sequential ramp, light → dark = low → high (ColorBrewer Blues[5]). Reads as
 *  density; 5 classes is the legibility sweet spot for a city grid. */
export const CHOROPLETH_RAMP: readonly string[] = [
	'#eff3ff',
	'#bdd7e7',
	'#6baed6',
	'#3182bd',
	'#08519c'
];

/** Fill for features missing the attribute (no observation) — a faint tint that
 *  reads as "no data", not zero. */
export const NO_DATA_COLOR = 'rgba(15,23,42,0.06)';

/** A classed colour scale: `colors` low→high with `colors.length - 1` interior
 *  `breaks`. `min`/`max` bound the legend. */
export interface ChoroplethScale {
	breaks: number[];
	colors: string[];
	min: number;
	max: number;
}

/** Pick `n` evenly-spaced colours from a ramp (n ≤ ramp.length keeps the ends). */
function sampleRamp(ramp: readonly string[], n: number): string[] {
	if (n <= 1) return [ramp[ramp.length - 1]];
	if (n >= ramp.length) return [...ramp];
	return Array.from({ length: n }, (_, i) => ramp[Math.round((i / (n - 1)) * (ramp.length - 1))]);
}

/** Build a colour scale from the server-computed choropleth metadata (the class
 *  breaks + bounds the manifest carries, shared by every tile + the legend). The
 *  frontend owns only the colour mapping: `breaks.length + 1` ramp colours. */
export function choroplethScaleFromMeta(
	meta: { breaks: number[]; min: number; max: number },
	ramp: readonly string[] = CHOROPLETH_RAMP
): ChoroplethScale {
	return {
		breaks: meta.breaks,
		colors: sampleRamp(ramp, meta.breaks.length + 1),
		min: meta.min,
		max: meta.max
	};
}

/** Build a choropleth scale CLIENT-side from a raw value array (quantile breaks),
 *  for indicator results that have no server-computed `choropleth` metadata (the
 *  Results explorer joins per-feature values fetched from the values endpoint). The
 *  twin of `choroplethScaleFromMeta` — same `{breaks, colors, min, max}` shape, so
 *  the map step + legend + chart all consume it identically. Uses `classes-1`
 *  interior quantile breaks; collapses to fewer classes when values repeat (a
 *  near-constant metric) so breaks stay strictly increasing. */
export function choroplethScaleFromValues(
	values: number[],
	classes = CHOROPLETH_RAMP.length,
	ramp: readonly string[] = CHOROPLETH_RAMP
): ChoroplethScale {
	const sorted = values.filter((v) => Number.isFinite(v)).sort((a, b) => a - b);
	if (sorted.length === 0) return { breaks: [], colors: [ramp[ramp.length - 1]], min: 0, max: 0 };
	const min = sorted[0];
	const max = sorted[sorted.length - 1];
	const q = (p: number): number => {
		const i = p * (sorted.length - 1);
		const lo = Math.floor(i);
		const hi = Math.ceil(i);
		return sorted[lo] + (sorted[hi] - sorted[lo]) * (i - lo);
	};
	const breaks: number[] = [];
	for (let k = 1; k < classes; k++) breaks.push(q(k / classes));
	// Strictly-increasing interior breaks only (drop dupes + the bounds).
	const uniq = [...new Set(breaks)].filter((b) => b > min && b < max);
	return { breaks: uniq, colors: sampleRamp(ramp, uniq.length + 1), min, max };
}

/** The class colour a single value maps to under a choropleth scale — the JS twin
 *  of the MapLibre `step` expression in `choroplethFillPaint` (value < breaks[0] →
 *  colors[0]; breaks[i-1] ≤ value < breaks[i] → colors[i]; ≥ last break → last
 *  colour). Lets a chart colour by the SAME scale the
 *  map paints, so map + legend + chart never drift. */
export function colorForValue(scale: ChoroplethScale, value: number): string {
	const { breaks, colors } = scale;
	let i = 0;
	while (i < breaks.length && value >= breaks[i]) i++;
	return colors[Math.min(i, colors.length - 1)];
}

/** Paint for a choropleth fill layer: a `step` over the attribute value (with a
 *  no-data case for features lacking the observation), plus a SUBTLE hairline
 *  outline. The outline is a faint white seam — not the layer's solid colour —
 *  because a dense grid (thousands of cells) drawn with a strong border turns into
 *  an opaque mesh that hides the ramp; a faint seam just separates neighbours.
 *  Hover brightens the fill + accents the seam, like the flat fill. */
export function choroplethFillPaint(
	attribute: string,
	scale: ChoroplethScale,
	opacity: number,
	zoomScaling = true
): { fill: FillLayerSpecification['paint']; outline: LineLayerSpecification['paint'] } {
	let colorExpr: ExpressionSpecification | string;
	if (scale.breaks.length === 0) {
		colorExpr = scale.colors[0];
	} else {
		const step: unknown[] = ['step', ['to-number', ['get', attribute]], scale.colors[0]];
		scale.breaks.forEach((b, i) => step.push(b, scale.colors[i + 1]));
		colorExpr = step as ExpressionSpecification;
	}
	const withNoData = [
		'case',
		['has', attribute],
		colorExpr,
		NO_DATA_COLOR
	] as unknown as ExpressionSpecification;
	return {
		fill: {
			'fill-color': withNoData,
			'fill-opacity': hoverCase(opacity, Math.min(1, opacity + HOVER.opacityBoost))
		},
		outline: {
			'line-color': hoverCase('rgba(255,255,255,0.35)', HOVER.color),
			'line-width': zoomWidth(STROKE_SHAPE, 0.3, zoomScaling)
		}
	};
}

/** Choropleth paint for a POINT layer (sample_point indicator results): the same
 *  classed `step` over the attribute as `choroplethFillPaint`, but on `circle-color`
 *  with a zoom-scaled radius. Lets the Results map render a per-sample-point metric
 *  as graduated dots sharing the SAME scale the grid choropleth + legend + chart use. */
export function choroplethCirclePaint(
	attribute: string,
	scale: ChoroplethScale,
	opacity: number,
	radiusPx = 4,
	zoomScaling = true
): CircleLayerSpecification['paint'] {
	let colorExpr: ExpressionSpecification | string;
	if (scale.breaks.length === 0) {
		colorExpr = scale.colors[0];
	} else {
		const step: unknown[] = ['step', ['to-number', ['get', attribute]], scale.colors[0]];
		scale.breaks.forEach((b, i) => step.push(b, scale.colors[i + 1]));
		colorExpr = step as ExpressionSpecification;
	}
	const withNoData = [
		'case',
		['has', attribute],
		colorExpr,
		NO_DATA_COLOR
	] as unknown as ExpressionSpecification;
	return {
		'circle-color': withNoData,
		'circle-radius': zoomWidth(CIRCLE_SHAPE, radiusPx, zoomScaling),
		'circle-opacity': hoverCase(opacity, 1),
		'circle-stroke-color': HOVER.haloColor,
		'circle-stroke-width': hoverCase(0, HOVER.haloWidth)
	};
}

/** Paint for a point `circle` layer. Hover makes it fully opaque + adds a white
 *  halo (the radius stays the zoom interpolation). */
export function circlePaint(
	style: ResolvedLayerStyle,
	zoomScaling: boolean
): CircleLayerSpecification['paint'] {
	return {
		'circle-color': style.color,
		'circle-radius': zoomWidth(CIRCLE_SHAPE, style.size, zoomScaling),
		'circle-opacity': hoverCase(style.opacity, 1),
		'circle-stroke-color': HOVER.haloColor,
		'circle-stroke-width': hoverCase(0, HOVER.haloWidth)
	};
}
