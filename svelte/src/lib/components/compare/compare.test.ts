import { describe, expect, it } from 'vitest';
import { compareCsv, compareSections } from './compare';
import type { CitySummary } from '#lib/api/citySummary.js';
import type { PublishedMetric } from '#lib/api/metrics.js';
import { servedIn } from '#lib/test/topics.js';

const metric = (
	key: string,
	place: ReturnType<typeof servedIn>,
	slug: string,
	unit: string,
	shortLabel = key
) =>
	({
		key,
		label: key,
		summary: '',
		unit_label: unit,
		short_label: shortLabel,
		...place,
		grains: [{ grain: 'region', slug, label: 'Whole city', unit_label: unit, basis_note: '' }]
	}) as PublishedMetric;

const CATALOG = [
	metric(
		'Access to a convenience store',
		servedIn('access', 'food_shops'),
		'conv',
		'% with access',
		'Convenience store'
	),
	metric('Food market', servedIn('access', 'food_shops'), 'food', '% with access'),
	metric('City population', servedIn('city_profile'), 'pop', 'people')
];

const city = (values: Record<string, number>): CitySummary => ({
	figures: Object.entries(values).map(([slug, value]) => ({ slug, value }))
});

describe('compareSections', () => {
	it('lines the cities up per measure, City profile first, marking the best share', () => {
		const sections = compareSections(CATALOG, [
			city({ conv: 78.4, pop: 873_400 }),
			city({ conv: 83, pop: 379_235 }),
			null
		]);
		expect(sections.map((s) => s.label)).toEqual(['City profile', 'Access']);
		const [population] = sections[0].rows;
		// A bigger city is not a better one: counts are never marked.
		expect(population).toMatchObject({
			values: [873_400, 379_235, null],
			share: false,
			best: null
		});
		const [convenience] = sections[1].rows;
		expect(convenience).toMatchObject({ shortLabel: 'Convenience store', group: 'Food shops' });
		expect(population.group).toBeNull();
		expect(convenience).toMatchObject({ values: [78.4, 83, null], share: true, best: 1 });
		// No city has the food market share: no row.
		expect(sections[1].rows).toHaveLength(1);
	});

	it('marks nothing with a single value to compare', () => {
		const [section] = compareSections(CATALOG, [city({ conv: 78.4 }), null]);
		expect(section.rows[0].best).toBeNull();
	});
});

it('exports one column per city, quoting what needs it', () => {
	const sections = compareSections(CATALOG, [city({ conv: 78.4 }), city({ conv: 83 })]);
	expect(compareCsv(sections, ['Turin', 'Las Palmas, GC'])).toBe(
		'Topic,Measure,Unit,Turin,"Las Palmas, GC"\n' +
			'Access,Access to a convenience store,% with access,78.4,83\n'
	);
});
