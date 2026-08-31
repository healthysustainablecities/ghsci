import { describe, expect, it } from 'vitest';
import type { IndicatorListItem } from '$lib/api/indicators';
import type { PublishedMetric } from '$lib/api/metrics';
import { buildPickableMetrics } from './indicatorModel';

function item(partial: Partial<IndicatorListItem> & { slug: string }): IndicatorListItem {
	return {
		name: partial.slug,
		description: null,
		category: null,
		result_grain: 'grid_cell',
		value_type: 'numeric',
		unit: null,
		execution_order: 0,
		parameters_schema: {},
		computed: true,
		result_set_id: null,
		completed_at: null,
		network_mode: null,
		...partial
	} as IndicatorListItem;
}

function metric(partial: Partial<PublishedMetric> & { key: string }): PublishedMetric {
	return {
		label: partial.key,
		summary: 'A sentence about it.',
		unit_label: '% with access',
		topic_label: 'Access to destinations',
		grains: [],
		...partial
	} as PublishedMetric;
}

const gridGrain = (slug: string) => ({
	grain: 'grid_cell',
	slug,
	label: 'Map grid',
	unit_label: 'access score (0–100)',
	basis_note: 'Averaged across the sample points inside each map square.'
});
const regionGrain = (slug: string) => ({
	grain: 'region',
	slug,
	label: 'Whole city',
	unit_label: '% with access',
	basis_note: 'Averaged across the whole city, weighted by where people live.'
});

describe('buildPickableMetrics', () => {
	it('resolves the two grains into named slots, carrying each surface its own basis', () => {
		const [resolved] = buildPickableMetrics(
			[metric({ key: 'access', grains: [gridGrain('pct_access'), regionGrain('pop_pct_access')] })],
			[item({ slug: 'pct_access' }), item({ slug: 'pop_pct_access', result_grain: 'region' })]
		);
		expect(resolved.paint?.item.slug).toBe('pct_access');
		expect(resolved.paint?.grainLabel).toBe('Map grid');
		expect(resolved.kpi?.item.slug).toBe('pop_pct_access');
		expect(resolved.kpi?.basisNote).toMatch(/weighted by where people live/);
	});

	it('keeps a city-only metric, with nothing to paint', () => {
		const [resolved] = buildPickableMetrics(
			[metric({ key: 'city_population', grains: [regionGrain('region_population')] })],
			[item({ slug: 'region_population', result_grain: 'region' })]
		);
		expect(resolved.paint).toBeNull();
		expect(resolved.kpi?.item.slug).toBe('region_population');
	});

	it('excludes a computed NON-NUMERIC metric rather than offering a dead row', () => {
		// The bug this replaces: the picker tested only `computed` and the grain, so a
		// non-numeric result listed and then silently did nothing when clicked.
		const built = buildPickableMetrics(
			[metric({ key: 'text_metric', grains: [gridGrain('some_text_slug')] })],
			[item({ slug: 'some_text_slug', value_type: 'text' })]
		);
		expect(built).toEqual([]);
	});

	it('drops a metric with no computed results at all', () => {
		const built = buildPickableMetrics(
			[metric({ key: 'access', grains: [gridGrain('pct_access')] })],
			[item({ slug: 'pct_access', computed: false })]
		);
		expect(built).toEqual([]);
	});

	it('keeps a metric whose city figure resolved even when its map surface has not', () => {
		const [resolved] = buildPickableMetrics(
			[metric({ key: 'access', grains: [gridGrain('pct_access'), regionGrain('pop_pct_access')] })],
			[
				item({ slug: 'pct_access', computed: false }),
				item({ slug: 'pop_pct_access', result_grain: 'region' })
			]
		);
		expect(resolved.paint).toBeNull();
		expect(resolved.kpi?.item.slug).toBe('pop_pct_access');
	});

	it('preserves the backend order instead of re-sorting', () => {
		const built = buildPickableMetrics(
			[
				metric({ key: 'zebra', grains: [gridGrain('z')] }),
				metric({ key: 'alpha', grains: [gridGrain('a')] })
			],
			[item({ slug: 'z' }), item({ slug: 'a' })]
		);
		expect(built.map((m) => m.key)).toEqual(['zebra', 'alpha']);
	});
});
