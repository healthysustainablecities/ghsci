import { expect, it } from 'vitest';
import { areaNames, changeCsv, changeSections, type ChangeFigure } from './snapshotChange';
import type { PublishedMetric } from '#lib/api/metrics.js';
import { servedIn } from '#lib/test/topics.js';

const metric = (key: string, place: ReturnType<typeof servedIn>, slug: string, unit: string) =>
	({
		key,
		label: key,
		short_label: key,
		...place,
		grains: [
			{ grain: 'region', slug, unit_label: unit },
			{ grain: 'custom_area', slug: `area_${slug}`, unit_label: unit }
		]
	}) as PublishedMetric;

const figure = (slug: string, over: Partial<ChangeFigure> = {}): ChangeFigure => ({
	area: null,
	slug,
	older_published: 40,
	older: 42,
	newer: 50,
	newer_published: 50,
	revision: 2,
	change: 8,
	within_revision: false,
	broken: null,
	...over
});

const CATALOG = [
	metric('Food market', servedIn('access', 'food_shops'), 'food', '% with access'),
	metric('City population', servedIn('city_profile'), 'pop', 'people')
];
const FIGURES = [
	figure('food'),
	figure('pop', { older: null, revision: null, change: null, broken: 'population' }),
	figure('not_in_the_catalog'),
	figure('area_food', { area: 'North, old', change: 1 })
];

it('gives the measures of the city, or of one area, by topic', () => {
	const city = changeSections(CATALOG, FIGURES, null);
	expect(city.map((s) => [s.label, s.rows.map((r) => r.key)])).toEqual([
		['City profile', ['City population']],
		['Access', ['Food market']]
	]);
	expect(city[1].rows[0].group).toBe('Food shops');
	expect(areaNames(FIGURES)).toEqual(['North, old']);
	const [north] = changeSections(CATALOG, FIGURES, 'North, old');
	expect(north.rows.map((r) => [r.key, r.figure.change])).toEqual([['Food market', 1]]);
});

it('exports the city and every area, with an empty cell where there is no figure', () => {
	expect(changeCsv(CATALOG, FIGURES).trimEnd().split('\n')).toEqual([
		'area,topic,measure,unit,indicator,older_published,older,newer,newer_published,revision,change,within_revision,broken',
		',City profile,City population,people,pop,40,,50,50,,,false,population',
		',Access,Food market,% with access,food,40,42,50,50,2,8,false,',
		'"North, old",Access,Food market,% with access,area_food,40,42,50,50,2,1,false,'
	]);
});
