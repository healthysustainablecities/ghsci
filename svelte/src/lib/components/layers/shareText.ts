import * as m from '#lib/paraglide/messages.js';
import { formatNumber } from '#lib/utils.js';

const percent = (share: number) =>
	formatNumber(share, { style: 'percent', maximumFractionDigits: 0 });

/** A class's share of the people (0–1), as a whole percent. A share rounding to 0%
 *  or 100% that is neither says so, rather than hide a class's few people or claim
 *  it has them all. */
export function shareText(share: number | null): string {
	if (share === null) return '';
	if (share > 0 && share < 0.005) return m.legend_share_under({ share: percent(0.01) });
	if (share < 1 && share >= 0.995) return m.legend_share_over({ share: percent(0.99) });
	return percent(share);
}
