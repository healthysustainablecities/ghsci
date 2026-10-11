import { describe, expect, it } from 'vitest';
import { compareCsv, compareSections } from './compare';
import type { CitySummary } from '#lib/api/citySummary.js';
import type { PublishedMetric } from '#lib/api/metrics.js';
import { TOPIC_KEYS } from '#lib/test/topics.js';

const metric = (key: string, topic: string, slug: string, unit: string) =>
	({
		key,
		label: key,
		summary: '',
		unit_label: unit,
		topic: TOPIC_KEYS[topic],
		topic_label: topic,
		grains: [{ grain: 'region', slug, label: 'Whole city', unit_label: unit, basis_note: '' }]
	}) as PublishedMetric;

const CATALOG = [
	metric('Convenience store', 'Access to destinations', 'conv', '% with access'),
	metric('Fresh food market', 'Access to destinations', 'food', '% with access'),
	metric('City population', 'City profile', 'pop', 'people')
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
		expect(sections.map((s) => s.label)).toEqual(['City profile', 'Access to destinations']);
		const [population] = sections[0].rows;
		// A bigger city is not a better one: counts are never marked.
		expect(population).toMatchObject({
			values: [873_400, 379_235, null],
			share: false,
			best: null
		});
		const [convenience] = sections[1].rows;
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
			'Access to destinations,Convenience store,% with access,78.4,83\n'
	);
});
