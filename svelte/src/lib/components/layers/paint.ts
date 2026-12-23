// Shared MapLibre paint builders for the map's layers.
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
	HeatmapLayerSpecification,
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
 *  everything else is per-layer (`layers`, keyed by layer `id`, sparse). */
export interface MapPrefs {
	/** When true (default) sizes grow with zoom around the pixel value; when false
	 *  they are exactly the pixel value at every zoom. */
	zoomScaling: boolean;
	/** The colours of the Analysis page's maps: `topic`, the shared scale of what each
	 *  shows, or the id of one palette for them all (see `palettes.ts`). */
	mapColours: string;
	/** Global default choropleth classification (method + class count), applied to
	 *  every choropleth unless a per-layer override narrows it. Frontend-owned viz
	 *  state — the data layer never classifies. */
	classification: Classification;
	/** Per-layer style overrides keyed by layer `id`. A missing layer (or key) means
	 *  "use the catalog default". */
	layers: Record<string, LayerStyleOverride>;
}

export const DEFAULT_PREFS: MapPrefs = {
	zoomScaling: true,
	mapColours: 'topic',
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

/** The user's custom areas outlined: on the results map and the settings preview.
 *  Solid, not the grid's faint seam — a few polygons, and the outline may be all
 *  there is. */
export function areaOutlinePaint(theme: PaintTheme) {
	return { 'line-color': HOVER_ACCENT[theme], 'line-width': 1.2 };
}

/** The parts of custom areas outside the study region on the settings preview:
 *  greyed, as they are cut off before anything is counted. */
export const AREA_OUTSIDE_FILL_PAINT = { 'fill-color': '#6b7280', 'fill-opacity': 0.35 };

/** The custom areas that overlap another on the settings preview: tinted amber. */
export const AREA_OVERLAP_FILL_PAINT = { 'fill-color': '#f59e0b', 'fill-opacity': 0.25 };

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

/** The value to classify: the feature's own attribute, in its tile or GeoJSON. */
export const valueOf = (key: string): ExpressionSpecification =>
	['to-number', ['get', key]] as unknown as ExpressionSpecification;

/** Whether the feature HAS a value at all — the no-data test. It must be tested
 *  BEFORE any numeric branch, because `['to-number', null]` is 0 and a no-data
 *  feature would otherwise paint as zero. */
export const presentOf = (key: string): ExpressionSpecification =>
	['has', key] as unknown as ExpressionSpecification;

/** The value a hover over `feature` reports, or null for "nothing painted here".
 *
 *  It reads the attribute `valueOf` paints from, so the tooltip can never
 *  disagree with the colour under the cursor. */
export function hoverValue(
	feature: { properties?: unknown } | undefined,
	key: string
): number | null {
	if (!feature) return null;
	const raw = (feature.properties as Record<string, unknown> | null | undefined)?.[key];
	return typeof raw === 'number' && Number.isFinite(raw) ? raw : null;
}

/** The classed colour expression both choropleth paint builders share: a `step`
 *  over the value mapped to the scale's ramp colours, wrapped in a
 *  `case(present → step, NO_DATA_COLOR)` so features with no value read as "no
 *  data". A degenerate (no-break) scale collapses the `step` to its single colour.
 *  Used for BOTH `fill-color` and `circle-color` so the two transports paint
 *  byte-identical colours from one source. */
function choroplethColorExpr(attribute: string, scale: ChoroplethScale): ExpressionSpecification {
	let colorExpr: ExpressionSpecification | string;
	if (scale.breaks.length === 0) {
		colorExpr = scale.colors[0];
	} else {
		const step: unknown[] = ['step', valueOf(attribute), scale.colors[0]];
		scale.breaks.forEach((b, i) => step.push(b, scale.colors[i + 1]));
		colorExpr = step as ExpressionSpecification;
	}
	return [
		'case',
		presentOf(attribute),
		colorExpr,
		NO_DATA_COLOR
	] as unknown as ExpressionSpecification;
}

/** Paint for a choropleth fill layer: a `step` over the attribute value (with a
 *  no-data case for features lacking the observation), plus a SUBTLE hairline
 *  outline. The outline is a faint seam — not the layer's solid colour — because a
 *  dense grid (thousands of cells) drawn with a strong border turns into an opaque
 *  mesh that hides the ramp; a faint seam just separates neighbours.
 *  Hover brightens the fill + accents the seam, like the flat fill. */
export function choroplethFillPaint(
	attribute: string,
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

/** `#rrggbb` at `alpha`; any other colour string is returned as is (its opacity is
 *  then the shading's overall `heatmap-opacity` alone). */
function withAlpha(color: string, alpha: number): string {
	const hex = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(color);
	if (!hex) return color;
	const [r, g, b] = hex.slice(1).map((part) => parseInt(part, 16));
	return `rgba(${r},${g},${b},${alpha})`;
}

/** Paint for the density shading a dense point layer shows below `detailMinzoom`,
 *  where its points (30 m apart for sample points) merge on screen and the tiles
 *  carry no ids to hover. It keeps full strength up to `detailMinzoom`, where the
 *  dots (`circlePaint`) start, and fades out under them over the next zoom. The
 *  intensity rises with zoom because the points spread apart on screen as the map
 *  zooms in; without it the shading would vanish before the dots arrive. The
 *  layer's colour is the shading's, deepest where the points are densest. */
export function densityPaint(
	style: ResolvedLayerStyle,
	detailMinzoom: number
): HeatmapLayerSpecification['paint'] {
	return {
		'heatmap-weight': 0.03,
		'heatmap-intensity': ['interpolate', ['linear'], ['zoom'], 9, 0.5, detailMinzoom, 2],
		'heatmap-radius': ['interpolate', ['linear'], ['zoom'], 9, 3, 12, 8, detailMinzoom, 14],
		'heatmap-color': [
			'interpolate',
			['linear'],
			['heatmap-density'],
			0,
			withAlpha(style.color, 0),
			0.2,
			withAlpha(style.color, 0.25),
			0.5,
			withAlpha(style.color, 0.5),
			1,
			withAlpha(style.color, 0.8)
		],
		'heatmap-opacity': [
			'interpolate',
			['linear'],
			['zoom'],
			detailMinzoom,
			style.opacity,
			detailMinzoom + 1,
			0
		]
	};
}
