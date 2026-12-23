// Pure, framework-agnostic choropleth CLASSIFICATION: a value array → interior
// class breaks under a chosen method + class count. No Svelte / MapLibre / colour —
// this is the data→breaks step, reusable by ANY choropleth (the results map and
// its legend). Colour mapping lives in `scale.ts` + `palettes.ts`; the
// MapLibre paint expressions live in `components/layers/paint.ts`. Methods sit in a
// small registry so adding/removing one is local.
import { bisectRight, quantileSorted } from 'd3-array';
import { ckmeans } from 'simple-statistics';

/** Classification scheme. `quantile` = equal-count bins (a floor holding a bin's
 *  share or more is a bin of its own); `equal` = equal-width
 *  bins; `natural` = ckmeans optimal 1-D clustering (the modern natural-breaks —
 *  simple-statistics deprecated Jenks in favour of ckmeans). */
export type ClassMethod = 'quantile' | 'equal' | 'natural';

export interface Classification {
	method: ClassMethod;
	classes: number;
}

/** The app-wide default applied to every choropleth until a per-layer override is
 *  set (see `MapPrefs`). Five quantile classes: more, and
 *  neighbours on the shared colour scales get hard to tell apart. */
export const DEFAULT_CLASSIFICATION: Classification = { method: 'quantile', classes: 5 };

/** Allowed class-count range (d3 ColorBrewer `scheme*` arrays exist for 3..9). */
export const MIN_CLASSES = 3;
export const MAX_CLASSES = 9;

/** `min`/`max` are the EXTENT the breaks span — the data's own extent normally, or a
 *  caller-supplied fixed domain (see `classify`'s `domain`). Rank-based methods
 *  (quantile, natural) read `sorted` and ignore them. */
type BreakFn = (sorted: number[], classes: number, min: number, max: number) => number[];

/** Equal-count breaks: the R-7 percentiles at k / classes. */
const equalCount = (sorted: number[], classes: number): number[] =>
	// d3 `quantileSorted` is the same linear-interpolation (R-7) percentile the
	// hand-rolled `q(p)` computed; `sorted` is already ascending.
	Array.from(
		{ length: classes - 1 },
		(_, k) => quantileSorted(sorted, (k + 1) / classes) as number
	);

const METHODS: Record<ClassMethod, BreakFn> = {
	quantile: (sorted, classes) => {
		// A floor holding a class's share of the values or more (the zeros of a sparse
		// count: a 100 m cell rarely holds a restaurant) would take every break it
		// spans, and they would all dedupe away: 94 % zeros left one class, "0–9". The
		// floor gets a class of its own instead, and the values above it share the
		// rest by count. Below that share nothing changes.
		const above = bisectRight(sorted, sorted[0]);
		if (above >= sorted.length || above / sorted.length < 1 / classes) {
			return equalCount(sorted, classes);
		}
		const rest = sorted.slice(above);
		return [rest[0], ...equalCount(rest, classes - 1)];
	},
	equal: (_sorted, classes, min, max) => {
		const step = (max - min) / classes;
		return Array.from({ length: classes - 1 }, (_, k) => min + step * (k + 1));
	},
	natural: (sorted, classes) => {
		// ckmeans needs k ≤ #distinct values, else it throws — clamp. The break
		// between two clusters is the LOWER edge of the next cluster, matching the
		// `step` semantics used to paint (value ≥ break → next class).
		const k = Math.min(classes, new Set(sorted).size);
		if (k < 2) return [];
		return ckmeans(sorted, k)
			.slice(1)
			.map((cluster) => cluster[0]);
	}
};

/** Post-process raw method breaks into valid, strictly-increasing MapLibre `step`
 *  stops: de-duplicate, drop any at or below `min` or past `max`, sort ascending. A
 *  break AT `max` stays: `step` paints a value at a break in the class above it, so
 *  it is the class of the top value, and without it `{0, 1}` is one class.
 *  Breaks within a thousandth of each other merge into the lowest: they separate
 *  float noise around one value (one intersection in a cell of 0.01 km² is 99.998 to
 *  100.001 per km²), not anything a reader can see. Relative to the break, not to the
 *  range: on a skewed metric the low breaks are close in absolute terms, and they are
 *  the ones that show the most.
 *  A near-constant metric collapses to fewer classes HERE rather than emitting
 *  equal/duplicate breaks. Isolated + swappable — change the collapse policy in this
 *  one function; `classify`'s method dispatch and every downstream stage
 *  (`choroplethScale`, paint, legend) are untouched. */
export function dedupeBreaks(raw: number[], min: number, max: number): number[] {
	const kept: number[] = [];
	for (const b of [...raw].sort((x, y) => x - y)) {
		const last = kept.at(-1);
		if (b > min && b <= max && (last === undefined || b - last > Math.abs(b) / 1000)) {
			kept.push(b);
		}
	}
	return kept;
}

/** Class breaks (count ≤ `classes - 1`) for `values` under `method`.
 *  Always strictly increasing, above min and at most max, de-duplicated (via
 *  `dedupeBreaks`) — so the MapLibre `step` stops are valid and a near-constant
 *  metric collapses to fewer classes rather than emitting equal/duplicate breaks.
 *  Empty or single-valued input → `[]` (one class). Non-finite values are dropped.
 *
 *  `domain` pins the extent the breaks span to a FIXED `[min, max]` instead of the
 *  data's own — the same metric then classes identically in every city and every
 *  re-run, which is what makes two maps comparable (see `fixedScales`). With a
 *  domain the values only feed rank-based methods; an empty array still yields the
 *  domain's breaks rather than a degenerate scale. */
export function classify(
	values: ArrayLike<number>,
	{ method, classes }: Classification,
	domain?: readonly [number, number]
): number[] {
	let sorted: number[] = [];
	for (let index = 0; index < values.length; index += 1) {
		const value = values[index];
		if (Number.isFinite(value)) sorted.push(value);
	}
	sorted.sort((a, b) => a - b);
	// Within a fixed domain the noise separates nothing.
	if (!domain) sorted = mergeNoise(sorted);
	const n = sorted.length;
	if (classes < 2) return [];
	if (n === 0 && !domain) return [];
	const min = domain ? domain[0] : sorted[0];
	const max = domain ? domain[1] : sorted[n - 1];
	if (min === max) return [];
	return dedupeBreaks(METHODS[method](sorted, classes, min, max), min, max);
}

/** Sorted values equal to about 6 significant digits are one value: a raster of one
 *  value city-wide carries float32 noise, and that is not a class. Each value in a
 *  run of near-equal ones becomes the run's first. A scale with one value is one
 *  class, which paints every code (the last class runs to the top code). */
function mergeNoise(sorted: number[]): number[] {
	let first = sorted[0];
	return sorted.map((v) => {
		if (Math.abs(v - first) > 1e-6 * Math.max(Math.abs(v), Math.abs(first))) first = v;
		return first;
	});
}
