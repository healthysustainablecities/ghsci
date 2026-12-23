import * as m from '#lib/paraglide/messages.js';
import { formatNumber } from '#lib/utils.js';

/** Where a benchmark stands along a legend of equally wide classes, counted in
 *  classes: as far into its class as it is between that class's values, or at the
 *  legend's end, in words, when every square is on one side of it. */
export function benchmarkMark(
	value: number,
	{ breaks, min, max }: { breaks: readonly number[]; min: number; max: number }
): { at: number; label: string } {
	const text = { value: formatNumber(value) };
	if (value <= min) return { at: 0, label: m.legend_benchmark_all_above(text) };
	if (value > max) return { at: breaks.length + 1, label: m.legend_benchmark_all_below(text) };
	const edges = [min, ...breaks, max];
	const index = Math.min(breaks.filter((at) => at <= value).length, breaks.length);
	const width = edges[index + 1] - edges[index];
	return {
		at: index + (width > 0 ? (value - edges[index]) / width : 1),
		label: m.legend_benchmark(text)
	};
}
