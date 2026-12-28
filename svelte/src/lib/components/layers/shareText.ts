import * as m from '#lib/paraglide/messages.js';
import { formatHeadline, formatNumber } from '#lib/utils.js';

// How the app writes a percentage: the sign, and the space before it, are the language's.

/** A share (0–1) as a whole percent. */
export const wholePercent = (share: number): string =>
	formatNumber(share, { style: 'percent', maximumFractionDigits: 0 });

/** A figure of 0 to 100 to a tenth, always, as `formatHeadline` rounds it. */
export const headlinePercent = (value: number): string =>
	formatNumber(value / 100, {
		style: 'percent',
		minimumFractionDigits: 1,
		maximumFractionDigits: 1
	});

/** A value with the unit the catalogue gives it: "40.0% with access", "5.7k people per km²". */
export function withUnit(value: number, unit: string): string {
	if (unit.startsWith('%')) return headlinePercent(value) + unit.slice(1);
	return `${formatHeadline(value, unit)} ${unit}`.trim();
}

/** A class's share of the people (0–1), as a whole percent. A share rounding to 0%
 *  or 100% that is neither says so, rather than hide a class's few people or claim
 *  it has them all. */
export function shareText(share: number | null): string {
	if (share === null) return '';
	if (share > 0 && share < 0.005) return m.legend_share_under({ share: wholePercent(0.01) });
	if (share < 1 && share >= 0.995) return m.legend_share_over({ share: wholePercent(0.99) });
	return wholePercent(share);
}
