// The bars of a metric's distribution chart: how many people live at each value.
//
// The map's own classes hold about the same number of squares each, so counted as
// bars they would all look alike. The bars are cut in equal steps instead, and only
// take the map's colours.
import type { ClassTally } from './legend';
import type { ChoroplethScale } from './scale';

/** Limits asked of the server at most, one fewer than it accepts (`_MAX_BREAKS`). */
const MAX_LIMITS = 23;

export interface DistributionBar {
	/** Null: open below. */
	low: number | null;
	/** Null: open above. */
	high: number | null;
	color: string;
	/** Share of the people, 0–1. */
	share: number;
}

/** The limits between the bars, low to high: equal steps of 1, 2, 2.5 or 5 × 10ⁿ,
 *  the smallest that fit. Empty when there is nothing to divide.
 *
 *  They count from `target` when there is one, so no bar straddles it, and else
 *  from 0. They span the 1st to the 99th percentile of the squares, or the unit's
 *  fixed `domain`, stretched to the target; the first and last bars are open. */
export function distributionLimits(
	percentiles: ArrayLike<number>,
	domain: readonly [number, number] | null,
	target: number | null
): number[] {
	const last = percentiles.length - 1;
	if (last < 1 || percentiles[0] === percentiles[last]) return [];
	const [from, to] = domain ?? [
		percentiles[Math.round(last * 0.01)],
		percentiles[Math.round(last * 0.99)]
	];
	const low = target === null ? from : Math.min(from, target);
	const high = target === null ? to : Math.max(to, target);
	if (!(high > low)) return [];

	const anchor = target ?? 0;
	const first = (step: number) => Math.ceil((low - anchor) / step);
	const final = (step: number) => Math.floor((high - anchor) / step);
	let step = 0;
	for (let power = Math.floor(Math.log10((high - low) / MAX_LIMITS)); !step; power += 1) {
		step =
			[1, 2, 2.5, 5]
				.map((m) => m * 10 ** power)
				.find((size) => final(size) - first(size) + 1 <= MAX_LIMITS) ?? 0;
	}

	// A bar below the smallest value would always be empty.
	const floor = target === null ? percentiles[0] : Math.min(percentiles[0], target);
	return Array.from({ length: final(step) - first(step) + 1 }, (_, i) =>
		// Drops the tail of 3 × 0.2 = 0.6000000000000001.
		Number((anchor + (first(step) + i) * step).toPrecision(12))
	).filter(
		(limit) => limit === target || (domain ? limit > domain[0] && limit < domain[1] : limit > floor)
	);
}

/** The bars between `limits`; null when `counts` hold no people. Undefined when they
 *  were taken at other limits: the last metric's, still there while the next is read. */
export function distributionBars(
	limits: readonly number[],
	counts: ClassTally,
	scale: ChoroplethScale
): DistributionBar[] | null | undefined {
	const people = counts.population;
	const total = people?.reduce((sum, n) => sum + n, 0) ?? 0;
	const sameLimits =
		counts.breaks.length === limits.length &&
		counts.breaks.every((stop, index) => stop === limits[index]);
	if (!sameLimits) return undefined;
	if (!people || !(total > 0)) return null;
	// As the map's `step` paints it: a value at a break is in the class above.
	const colorOf = (value: number) =>
		scale.colors[scale.breaks.filter((stop) => stop <= value).length];
	return people.map((n, index) => {
		const low = limits[index - 1] ?? null;
		const high = limits[index] ?? null;
		const middle = low !== null && high !== null ? (low + high) / 2 : (low ?? high ?? scale.min);
		return { low, high, color: colorOf(middle), share: n / total };
	});
}
