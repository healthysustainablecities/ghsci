import { describe, expect, it } from 'vitest';
import { servedIn } from '#lib/test/topics.js';
import type { ProjectMetric } from '#lib/api/metrics.js';
import type { WorkspaceIndicatorDescriptor } from '#lib/api/workspace.js';
import { buildPickableMetrics, upcomingTopics } from './indicatorModel';

function item(
	partial: Partial<WorkspaceIndicatorDescriptor> & { slug: string }
): WorkspaceIndicatorDescriptor {
	return {
		name: partial.slug,
		description: null,
		category: null,
		result_grain: 'grid_cell',
		computation_kind: 'accessibility',
		value_type: 'numeric',
		unit: null,
		aggregation_method: null,
		result_set_id: `00000000-0000-4000-8000-${partial.slug.padEnd(12, '0').slice(0, 12)}`,
		completed_at: null,
		network_mode: 'walking',
		opens_areas: false,
		...partial
	};
}

function metric(partial: Partial<ProjectMetric> & { key: string }): ProjectMetric {
	return {
		label: partial.key,
		summary: 'A sentence about it.',
		unit_label: '% with access',
		short_label: partial.key,
		...servedIn('access'),
		grains: [],
		display: 'shown',
		default_display: 'shown',
		...partial
	} as ProjectMetric;
}

const gridGrain = (slug: string) => ({
	grain: 'grid_cell',
	slug,
	label: 'Map grid',
	unit_label: 'access score (0–100)',
	basis_note: 'Averaged across the sample points inside each map square.',
	binary: false,
	shared_squares: false,
	binary_yes: null,
	binary_no: null
});
const regionGrain = (slug: string) => ({
	grain: 'region',
	slug,
	label: 'Whole city',
	unit_label: '% with access',
	basis_note: 'Averaged across the whole city, weighted by where people live.',
	binary: false,
	shared_squares: false,
	binary_yes: null,
	binary_no: null
});

describe('buildPickableMetrics', () => {
	it('resolves the map grain, carrying its own unit and basis', () => {
		const [resolved] = buildPickableMetrics(
			[metric({ key: 'access', grains: [gridGrain('pct_access'), regionGrain('pop_pct_access')] })],
			[item({ slug: 'pct_access' }), item({ slug: 'pop_pct_access', result_grain: 'region' })]
		);
		expect(resolved.paint.item.slug).toBe('pct_access');
		expect(resolved.paint.grainLabel).toBe('Map grid');
		expect(resolved.paint.unitLabel).toBe('access score (0–100)');
		expect(resolved.paint.basisNote).toMatch(/inside each map square/);
	});

	it('gives a yes/no grid grain its two answers, and any other none', () => {
		const built = buildPickableMetrics(
			[
				metric({
					key: 'heat',
					grains: [{ ...gridGrain('h'), binary: true, binary_yes: 'Most vulnerable' }]
				}),
				metric({ key: 'access', grains: [gridGrain('a')] })
			],
			[item({ slug: 'h' }), item({ slug: 'a' })]
		);
		expect(built.map((m) => m.paint.answers)).toEqual([
			{ yes: 'Most vulnerable', no: null },
			undefined
		]);
	});

	it('marks a grain whose squares can share a value', () => {
		const built = buildPickableMetrics(
			[
				metric({ key: 'heat', grains: [{ ...gridGrain('h'), shared_squares: true }] }),
				metric({ key: 'access', grains: [gridGrain('a')] })
			],
			[item({ slug: 'h' }), item({ slug: 'a' })]
		);
		expect(built.map((m) => !!m.paint.sharedSquares)).toEqual([true, false]);
	});

	it('drops a whole-city-only metric: there is nothing to paint', () => {
		const built = buildPickableMetrics(
			[metric({ key: 'city_population', grains: [regionGrain('region_population')] })],
			[item({ slug: 'region_population', result_grain: 'region' })]
		);
		expect(built).toEqual([]);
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

	it('drops a metric whose map surface has not resolved, even with a city figure', () => {
		const built = buildPickableMetrics(
			[metric({ key: 'access', grains: [gridGrain('pct_access'), regionGrain('pop_pct_access')] })],
			[item({ slug: 'pop_pct_access', result_grain: 'region' })]
		);
		expect(built).toEqual([]);
	});

	it('keeps a hidden metric: downloads read it', () => {
		const built = buildPickableMetrics(
			[metric({ key: 'kept', display: 'hidden', grains: [gridGrain('k')] })],
			[item({ slug: 'k' })]
		);
		expect(built.map((m) => [m.key, m.display])).toEqual([['kept', 'hidden']]);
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

describe('the indicator panel', () => {
	const published = (key: string, topic: 'access' | 'walkability', slugs: string[]) =>
		({
			key,
			label: key,
			summary: `${key} summary`,
			unit_label: 'u',
			short_label: key,
			...servedIn(topic, topic === 'access' ? 'food_shops' : null),
			grains: slugs.map((slug) => ({
				grain: 'grid_cell',
				slug,
				label: 'Map grid',
				basis_note: ''
			})),
			display: 'shown'
		}) as unknown as ProjectMetric;

	it('previews only the metrics this run schedules, by topic, in catalog order', () => {
		const catalog = [
			published('Access to food', 'access', ['food']),
			published('Transit access', 'access', ['gtfs']),
			published('Walkability index', 'walkability', ['walk'])
		];
		expect(
			upcomingTopics(catalog, new Set(['food', 'walk'])).map(({ label, groups }) => [
				label,
				groups.map((group) => [group.label, group.items.map((item) => item.shortLabel)])
			])
		).toEqual([
			['Access', [['Food shops', ['Access to food']]]],
			['Walkability', [[null, ['Walkability index']]]]
		]);
		expect(upcomingTopics(catalog, new Set())).toEqual([]);
		// A whole-city figure is not on the map, so scheduling one promises nothing.
		const cityOnly = metric({ key: 'city_population', grains: [regionGrain('region_pop')] });
		expect(upcomingTopics([cityOnly], new Set(['region_pop']))).toEqual([]);
	});

	it('previews only the metrics the list will show', () => {
		const hidden = { ...published('Hidden one', 'walkability', ['walk']), display: 'hidden' };
		expect(upcomingTopics([hidden as ProjectMetric], null)).toEqual([]);
	});
});
