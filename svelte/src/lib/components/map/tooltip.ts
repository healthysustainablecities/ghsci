// A data-driven, map-agnostic tooltip descriptor + value formatters. A map layer
// gets a hover tooltip simply by registering a `TooltipDescriptor` with `MapHover`;
// the generic `FeatureTooltip` renders it from a feature's properties. Reusable
// across any map — nothing here knows about GHSCI layers (the per-layer descriptors
// live in `layers/layerCatalog.ts`).
//
// The minimal descriptor is `{ fields: [{ key, label }] }`: `format` is optional
// (plain string otherwise), `title` is optional, and `key` resolves dotted paths —
// so adding a field is one line.

import * as m from '#lib/paraglide/messages.js';
import { formatNumber } from '#lib/utils.js';

export type FeatureProps = Record<string, unknown>;

/** One label/value row. `key` resolves a (possibly dotted) path in the feature's
 *  properties; `format` is optional (defaults to string-coercion). */
interface TooltipField {
	key: string;
	label: string;
	format?: (value: unknown, props: FeatureProps) => string;
	/** Shown when the value is empty/absent, INSTEAD of dropping the row — for a
	 *  layer's headline value that should always read out (e.g. a choropleth cell
	 *  with no observation → "No data"). Omitted ⇒ empty rows are dropped (default). */
	placeholder?: string;
}

/** Declares a layer's hover tooltip. A layer shows a tooltip iff it has one. */
export interface TooltipDescriptor {
	/** Heading: a literal string, or a function of the feature's properties (e.g.
	 *  `(p) => p.name ?? 'Open space'`). Omitted or blank ⇒ no heading. */
	title?: string | ((props: FeatureProps) => string);
	fields: TooltipField[];
}

/** Resolve a dotted path (`addr.full`) against a properties object. MapLibre can
 *  hand a nested object back as a JSON string (tile round-trips), so a mid-path
 *  string is parsed on demand; a non-traversable path yields `undefined`. */
export function getPath(props: FeatureProps, path: string): unknown {
	let cur: unknown = props;
	for (const seg of path.split('.')) {
		if (cur == null) return undefined;
		if (typeof cur === 'string') {
			try {
				cur = JSON.parse(cur);
			} catch {
				return undefined;
			}
		}
		if (typeof cur !== 'object') return undefined;
		cur = (cur as Record<string, unknown>)[seg];
	}
	return cur;
}

const isEmpty = (v: unknown): boolean =>
	v == null || v === '' || (Array.isArray(v) && v.length === 0);

/** Opt-in value formatters for the common cases. A field with no `format` falls
 *  back to plain string coercion (and is skipped entirely when empty). */
export const fmt = {
	/** A count: rounded to a whole number with locale grouping — e.g. a grid cell's
	 *  population (the vectorised raster value can be fractional). */
	count: (v: unknown) => formatNumber(Math.round(Number(v))),
	// Units through Intl, so they read in the reader's language ("1.2 ha", "8 min").
	ha: (v: unknown) =>
		formatNumber(Number(v), {
			style: 'unit',
			unit: 'hectare',
			minimumFractionDigits: 1,
			maximumFractionDigits: 1
		}),
	minutes: (v: unknown) => formatNumber(Math.round(Number(v)), { style: 'unit', unit: 'minute' }),
	/** Classify a transit stop's `headway_min` against the two frequent-service
	 *  thresholds this app actually publishes — ≤20 min (WHO Healthy Cities lean) and
	 *  ≤30 min (Boeing & Higgs 2022) — which are the SAME cutoffs the
	 *  `sp_distance_pt_stop_headway_le_{20,30}_m` indicators gate on. So the popup states
	 *  what the analysis computed, rather than an invented band.
	 *
	 *  Classification belongs HERE, not in the loader: it is a view of `headway_min`, and
	 *  the client classifies what the backend serves. This replaces a `passes_threshold`
	 *  boolean the GtfsLoader used to bake into `attributes_json` against a configured
	 *  `threshold_class` — which froze one viz cutoff into the stored data and read as if
	 *  it drove those indicators. It never did; they gate on their own slug-encoded 20/30.
	 *
	 *  `gate` is the built methodology's `gtfs_coverage_gate` (v1: 0.8, none under legacy).
	 *  Under one, those indicators count a frequent headway only when the stop's
	 *  `service_coverage` (its share of the analysed days with service in the hours)
	 *  reaches it, so neither band is claimed below it. A stop measured on one day
	 *  (`coverage_unmeasured`) is not counted either; a stop whose coverage is unknown
	 *  otherwise passes on its headway, as in the indicator predicate. */
	headwayClass: (v: unknown, props: FeatureProps = {}, gate: number | null = null) => {
		// `v == null` FIRST, and not merely via `Number.isFinite`: `Number(null)` is 0, so a
		// stop with no measurable service (zero in-window trips → `headway_min: null`) would
		// classify as the BEST possible band. An unmeasurable headway is the worst case, not
		// the best — the same invariant the indicator predicate enforces. `fieldRow` already
		// drops empty values before formatting, but this is an exported formatter and the
		// wrong answer here is silent.
		if (v == null || v === '') return '';
		const min = Number(v);
		if (!Number.isFinite(min)) return '';
		if (min > 30) return m.map_tooltip_headway_infrequent();
		if (gate != null && props.coverage_unmeasured === true) return m.map_tooltip_headway_one_day();
		const coverage = props.service_coverage;
		if (gate != null && coverage != null && !(Number(coverage) >= gate))
			return m.map_tooltip_headway_some_days();
		return min <= 20 ? m.map_tooltip_headway_frequent() : m.map_tooltip_headway_within_30();
	},
	/** Map coded values to labels (e.g. pub_access OA→Public); unknown codes pass through. */
	map:
		(table: Record<string, string>) =>
		(v: unknown): string =>
			table[String(v)] ?? String(v)
};

/** A rendered row (label + display value). */
interface TooltipRow {
	label: string;
	value: string;
}

/** Render one field, or `null` when its value is empty (empty rows are dropped, so
 *  a sparse feature shows only what it has). */
export function fieldRow(field: TooltipField, props: FeatureProps): TooltipRow | null {
	const raw = getPath(props, field.key);
	if (isEmpty(raw)) {
		return field.placeholder ? { label: field.label, value: field.placeholder } : null;
	}
	const value = field.format ? field.format(raw, props) : String(raw);
	return value === '' ? null : { label: field.label, value };
}

/** The non-empty rows for a descriptor + feature. */
export function tooltipRows(descriptor: TooltipDescriptor, props: FeatureProps): TooltipRow[] {
	return descriptor.fields
		.map((f) => fieldRow(f, props))
		.filter((r): r is TooltipRow => r !== null);
}

/** The heading: the descriptor's `title` (string or fn), or '' when it has none. */
export function tooltipTitle(descriptor: TooltipDescriptor, props: FeatureProps): string {
	const t = typeof descriptor.title === 'function' ? descriptor.title(props) : descriptor.title;
	return t?.trim() ? t : '';
}
