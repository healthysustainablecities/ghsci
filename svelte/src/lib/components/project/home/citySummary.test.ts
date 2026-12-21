import { expect, test } from 'vitest';
import { cityFacts } from './citySummary';
import type { ProjectMetric } from '#lib/api/metrics.js';

const metric = (label: string, slug: string, unit: string) =>
	({
		key: slug,
		label,
		grains: [{ grain: 'region', slug, label: 'Whole city', unit_label: unit, basis_note: '' }],
		display: 'shown'
	}) as unknown as ProjectMetric;

const CATALOG = [
	metric('Access to a convenience store', 'pop_conv', '% with access'),
	metric('Population density', 'pop_per_sqkm', 'people per km²'),
	metric('City area', 'region_area_sqkm', 'km²'),
	metric('City population', 'region_population', 'people')
];
const FIGURES = [
	{ slug: 'pop_conv', value: 64.89 },
	{ slug: 'pop_per_sqkm', value: 737 },
	{ slug: 'region_area_sqkm', value: 260.65 },
	{ slug: 'region_population', value: 192_013 }
];

test('the card states the city itself, in a fixed order, skipping what it lacks', () => {
	expect(cityFacts(CATALOG, FIGURES).map((fact) => [fact.label, fact.unit])).toEqual([
		['City population', 'people'],
		['City area', 'km²'],
		['Population density', 'people per km²']
	]);
});

test('the card keeps a hidden fact, not one that is off', () => {
	const facts = (display: ProjectMetric['display']) =>
		cityFacts(
			CATALOG.map((m) => (m.key === 'region_population' ? { ...m, display } : m)),
			FIGURES
		).map((fact) => fact.key);
	expect(facts('hidden')).toContain('region_population');
	expect(facts('off')).not.toContain('region_population');
});
