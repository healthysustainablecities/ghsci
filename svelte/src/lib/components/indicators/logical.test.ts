import { describe, expect, it } from 'vitest';
import type { IndicatorListItem } from '$lib/api/indicators';
import type { MetricFamily } from '$lib/api/metrics';
import { aggregateState, computedCount, groupByMetricFamily } from './logical';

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

function family(
	partial: Partial<MetricFamily> & { key: string; grains: MetricFamily['grains'] }
): MetricFamily {
	return {
		name: partial.key,
		category: null,
		default_grain: partial.grains[0]?.grain ?? 'grid_cell',
		...partial
	} as MetricFamily;
}

describe('groupByMetricFamily', () => {
	it('collapses a multi-grain family to one row with its members, ordered as given', () => {
		const families = [
			family({
				key: 'access_fresh_food',
				name: 'Access to fresh food market',
				category: 'accessibility',
				grains: [
					{ grain: 'sample_point', slug: 'sp_access_fresh_food_market_score' },
					{ grain: 'grid_cell', slug: 'pct_access_500m_fresh_food_market_score' },
					{ grain: 'region', slug: 'pop_pct_access_500m_fresh_food_market_score' }
				]
			})
		];
		const items = [
			item({
				slug: 'sp_access_fresh_food_market_score',
				result_grain: 'sample_point',
				description: 'Whether a fresh food market is within reach of each sample point.'
			}),
			item({ slug: 'pct_access_500m_fresh_food_market_score', result_grain: 'grid_cell' }),
			item({ slug: 'pop_pct_access_500m_fresh_food_market_score', result_grain: 'region' })
		];
		const cards = groupByMetricFamily(families, items);
		expect(cards).toHaveLength(1);
		expect(cards[0].key).toBe('accessibility');
		expect(cards[0].metrics).toHaveLength(1);
		expect(cards[0].metrics[0].members.map((m) => m.result_grain)).toEqual([
			'sample_point',
			'grid_cell',
			'region'
		]);
		// Metric description is taken from the finest-grain member.
		expect(cards[0].metrics[0].description).toBe(
			'Whether a fresh food market is within reach of each sample point.'
		);
	});

	it('buckets families by the family category (rollups rejoin their base card)', () => {
		// A grid rollup's own category would be "aggregation", but the family carries
		// the finest member's category — so the whole metric lands in one card.
		const families = [
			family({ key: 'm1', category: 'accessibility', grains: [{ grain: 'grid_cell', slug: 'a' }] }),
			family({ key: 'm2', category: 'population', grains: [{ grain: 'grid_cell', slug: 'b' }] })
		];
		const cards = groupByMetricFamily(families, [item({ slug: 'a' }), item({ slug: 'b' })]);
		expect(cards.map((c) => c.key)).toEqual(['population', 'accessibility']); // FAMILY_ORDER
	});

	it('orders metrics within a family by run order, not alphabetically', () => {
		// A grid-cell rollup ("Grid-cell mean…") whose name sorts BEFORE its
		// sample-point producer ("Local neighbourhood…") must still render AFTER it,
		// because the producer runs first (lower execution_order).
		const families = [
			family({ key: 'roll', category: 'density', grains: [{ grain: 'grid_cell', slug: 'roll' }] }),
			family({
				key: 'prod',
				category: 'density',
				grains: [{ grain: 'sample_point', slug: 'prod' }]
			})
		];
		const items = [
			item({ slug: 'roll', name: 'Grid-cell mean density', execution_order: 20 }),
			item({ slug: 'prod', name: 'Local neighbourhood density', execution_order: 3 })
		];
		const cards = groupByMetricFamily(families, items);
		expect(cards[0].metrics.map((m) => m.key)).toEqual(['prod', 'roll']);
	});

	it('skips members the listing does not carry, and drops empty families', () => {
		const families = [
			family({
				key: 'half',
				category: 'accessibility',
				grains: [
					{ grain: 'sample_point', slug: 'present' },
					{ grain: 'grid_cell', slug: 'absent' }
				]
			}),
			family({
				key: 'gone',
				category: 'accessibility',
				grains: [{ grain: 'grid_cell', slug: 'missing' }]
			})
		];
		const cards = groupByMetricFamily(families, [
			item({ slug: 'present', result_grain: 'sample_point' })
		]);
		expect(cards).toHaveLength(1);
		expect(cards[0].metrics).toHaveLength(1); // "gone" dropped (no members)
		expect(cards[0].metrics[0].members.map((m) => m.slug)).toEqual(['present']);
	});
});

describe('aggregateState', () => {
	const members = [item({ slug: 'a', computed: true }), item({ slug: 'b', computed: false })];

	it('is computed only when every grain is computed', () => {
		const all = [item({ slug: 'a', computed: true }), item({ slug: 'b', computed: true })];
		expect(aggregateState(all, null, false)).toBe('computed');
		expect(aggregateState(members, null, false)).toBe('idle'); // one not computed, no run
	});

	it('reflects the worst in-flight state (failed > running > pending)', () => {
		expect(aggregateState(members, new Map([['b', 'failed']]), true)).toBe('failed');
		expect(aggregateState(members, new Map([['b', 'running']]), true)).toBe('running');
		expect(aggregateState(members, null, true)).toBe('pending'); // running, b not yet computed
	});
});

describe('computedCount', () => {
	it('counts grains that currently have a result', () => {
		const members = [item({ slug: 'a', computed: true }), item({ slug: 'b', computed: false })];
		expect(computedCount(members, null)).toBe(1);
	});
});
