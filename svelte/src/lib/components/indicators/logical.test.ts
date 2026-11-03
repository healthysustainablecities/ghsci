import { describe, expect, it } from 'vitest';
import type { IndicatorListItem } from '#lib/api/indicators.js';
import { groupByFamily, indicatorState } from './logical';

function item(partial: Partial<IndicatorListItem> & { slug: string }): IndicatorListItem {
	return {
		name: partial.slug,
		category: null,
		result_grain: 'grid_cell',
		unit: null,
		execution_order: 0,
		computed: false,
		result_set_id: null,
		completed_at: null,
		...partial
	} as IndicatorListItem;
}

// `groupByMetricFamily` was tested here. It is gone: the Analysis view is metric-
// oriented and now builds its rows from the published catalog, covered by
// `components/analysis/indicatorModel.test.ts`. What remains in this module serves
// the per-slug settings surfaces.

describe('indicatorState', () => {
	it('reads the persisted computed flag, and pends an uncomputed row only mid-run', () => {
		expect(indicatorState(item({ slug: 'a', computed: true }), false)).toBe('computed');
		expect(indicatorState(item({ slug: 'b', computed: false }), false)).toBe('idle');
		expect(indicatorState(item({ slug: 'b', computed: false }), true)).toBe('pending');
	});
});

describe('groupByFamily', () => {
	const topics = [
		{ key: 'access', label: 'Access to destinations' },
		{ key: 'city_profile', label: 'City profile' }
	];

	it('groups by topic in the server order, with its heading; unknown or null is Other, last', () => {
		const groups = groupByFamily(
			[
				item({ slug: 'x', category: 'retired_category' }),
				item({ slug: 'area', category: 'city_profile' }),
				item({ slug: 'none' }),
				item({ slug: 'score', category: 'access' })
			],
			topics
		);
		expect(groups.map((g) => [g.key, g.label, g.rows.map((r) => r.slug)])).toEqual([
			['access', 'Access to destinations', ['score']],
			['city_profile', 'City profile', ['area']],
			['other', 'Other', ['none', 'x']]
		]);
	});
});
