import { render } from 'vitest-browser-svelte';
import { describe, expect, test } from 'vitest';
import CitySummary from './CitySummary.svelte';
import { citySections, headlineFigures, rankCounts, rankOf } from './citySummary';
import type { PublishedMetric } from '#lib/api/metrics.js';
import { topicIcon } from '#lib/components/indicators/families.js';
import { TOPIC_KEYS } from '#lib/test/topics.js';

const metric = (key: string, topic: string, slug: string, unit: string) =>
	({
		key,
		label: key,
		summary: `What ${key} measures.`,
		unit_label: unit,
		topic: TOPIC_KEYS[topic],
		topic_label: topic,
		grains: [
			{
				grain: 'grid_cell',
				slug: `grid_${slug}`,
				label: 'Map grid',
				unit_label: unit,
				basis_note: ''
			},
			{ grain: 'region', slug, label: 'Whole city', unit_label: unit, basis_note: '' }
		]
	}) as PublishedMetric;

const CATALOG = [
	metric('Access to a convenience store', 'Access to destinations', 'pop_conv', '% with access'),
	metric('Access to public open space', 'Access to destinations', 'pop_pos', '% with access'),
	metric(
		'Access to timetabled public transport',
		'Access to destinations',
		'pop_gtfs',
		'% with access'
	),
	metric(
		'Daily living amenities nearby',
		'Access to destinations',
		'pop_daily',
		'amenities nearby (0 to 3)'
	),
	metric('Dense enough for walking', 'Walkability', 'pop_dense', '% of people'),
	metric('City population', 'City profile', 'region_population', 'people')
];

// The 25-city quartiles the spatial report draws, for these two shares.
const CONV = { p25: 28.66, p50: 40.09, p75: 48.15 };
const OPEN_SPACE = { p25: 59.22, p50: 84.94, p75: 90.07 };

const FIGURES = [
	{ slug: 'pop_conv', value: 57.61, reference: CONV },
	{ slug: 'pop_pos', value: 75.61, reference: OPEN_SPACE },
	{ slug: 'pop_gtfs', value: 82.9 },
	{ slug: 'pop_daily', value: 2.11 },
	{ slug: 'pop_dense', value: 87.94 },
	{ slug: 'region_population', value: 873_400 }
];

describe('rankOf', () => {
	test('cuts at the reference quartiles, inclusive at each cut', () => {
		const reference = { p25: 20, p50: 40, p75: 60 };
		expect(rankOf(60, reference)).toBe('top');
		expect(rankOf(59.99, reference)).toBe('above');
		expect(rankOf(40, reference)).toBe('above');
		expect(rankOf(20, reference)).toBe('below');
		expect(rankOf(19.99, reference)).toBe('bottom');
		// Not rounded first: 91.36 is under a top-quarter mark of 91.40.
		expect(rankOf(91.36, { p25: 63.15, p50: 86.45, p75: 91.4 })).toBe('above');
	});
});

test('sections follow the catalog, City profile first, and only figures that exist', () => {
	const sections = citySections(CATALOG, [
		{ slug: 'pop_conv', value: 78.4, reference: { p25: 40, p50: 61, p75: 80 } },
		{ slug: 'region_population', value: 873_400 }
	]);
	expect(sections.map((s) => s.label)).toEqual(['City profile', 'Access to destinations']);
	expect(sections[1].tiles.map((t) => t.label)).toEqual(['Access to a convenience store']);
	expect(sections[1].tiles[0]).toMatchObject({ share: true, rank: 'above' });
	expect(sections[0].tiles[0]).toMatchObject({ share: false, rank: null });
	expect(citySections(CATALOG, [])).toEqual([]);
});

test('topics are known by key, whatever language their heading is in', () => {
	// A Spanish catalogue: City profile still comes first, and each topic keeps
	// the key its icon is drawn by.
	const spanish = CATALOG.map((m) => ({
		...m,
		topic_label: m.topic === 'city_profile' ? 'Perfil de la ciudad' : `(es) ${m.topic_label}`
	}));
	const sections = citySections(spanish, FIGURES);
	expect(sections.map((section) => [section.topic, section.label])).toEqual([
		['city_profile', 'Perfil de la ciudad'],
		['access', '(es) Access to destinations'],
		['walkability', '(es) Walkability']
	]);
	expect(topicIcon('city_profile')).not.toBe(topicIcon('unknown'));
});

test('rank counts cover only ranked shares, and are null with none', () => {
	expect(rankCounts(citySections(CATALOG, FIGURES))).toEqual({
		top: 1,
		above: 0,
		below: 1,
		bottom: 0
	});
	expect(rankCounts(citySections(CATALOG, [{ slug: 'region_population', value: 1 }]))).toBeNull();
});

test('the headline figures keep their order and skip what the city lacks', () => {
	expect(
		headlineFigures([
			{ slug: 'pop_daily_living', value: 2.11 },
			{ slug: 'region_population', value: 351_814 }
		]).map((figure) => figure.label)
	).toEqual(['Population', 'Daily needs nearby']);
});

test('a ranked share shows its bar against the 25 cities and the quartile it reaches', async () => {
	const screen = await render(CitySummary, {
		sections: citySections(CATALOG, FIGURES),
		computedAt: '2026-10-09T12:00:00Z'
	});

	await expect.element(screen.getByRole('heading', { name: 'City summary' })).toBeVisible();
	await expect.element(screen.getByText('Computed Oct 9, 2026')).toBeVisible();
	await expect
		.element(screen.getByRole('img', { name: '57.6%, against a 25-city median of 40.1%' }))
		.toBeInTheDocument();
	// Ranking table, then Standouts: each placing appears in both.
	expect(screen.getByText('Top quarter', { exact: true }).elements()).toHaveLength(2);
	expect(screen.getByText('Below median', { exact: true }).elements()).toHaveLength(2);
	await expect
		.element(screen.getByText('57.6%, 25-city median 40.1%; top quarter from 48.2%'))
		.toBeInTheDocument();
	// A share without a reference is drawn but not ranked; a score is neither.
	await expect.element(screen.getByText('No reference')).toBeInTheDocument();
	await expect.element(screen.getByText('amenities nearby (0 to 3)')).toBeInTheDocument();
	// The jump target of the project card's summary.
	expect(document.getElementById('rankings')).not.toBeNull();
});

test('topics without references read as compact cards of figures', async () => {
	const screen = await render(CitySummary, { sections: citySections(CATALOG, FIGURES) });

	const profile = screen.getByRole('list', { name: 'City profile' });
	await expect.element(profile.getByText('873,400')).toBeVisible();
	await expect.element(profile.getByText('people')).toBeVisible();
	const walkability = screen.getByRole('list', { name: 'Walkability' });
	await expect.element(walkability.getByText('87.9%')).toBeVisible();
	await expect
		.element(walkability.getByText('What Dense enough for walking measures.'))
		.toBeVisible();
});
