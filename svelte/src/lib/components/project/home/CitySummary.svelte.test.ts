import { render } from 'vitest-browser-svelte';
import { expect, test } from 'vitest';
import CitySummary from './CitySummary.svelte';
import { cityFacts, citySections } from './citySummary';
import type { ProjectMetric } from '#lib/api/metrics.js';
import { topicIcon } from '#lib/components/indicators/families.js';
import { TOPIC_KEYS } from '#lib/test/topics.js';

const BASIS = 'Averaged across the whole city, weighted by where people live.';

const metric = (label: string, topic: string, slug: string, unit: string) =>
	({
		key: slug,
		label,
		summary: `What ${label} measures.`,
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
			{ grain: 'region', slug, label: 'Whole city', unit_label: unit, basis_note: BASIS }
		],
		display: 'shown'
	}) as ProjectMetric;

// In the catalog's order: topic, then label.
const CATALOG = [
	metric('Access to a convenience store', 'Access to destinations', 'pop_conv', '% with access'),
	metric(
		'Access to any public transport',
		'Access to destinations',
		'pop_pct_access_500m_pt_any_score',
		'% with access'
	),
	metric(
		'Daily living amenities nearby',
		'Access to destinations',
		'pop_daily',
		'amenities nearby (0 to 3)'
	),
	metric('Dense enough for walking', 'Walkability', 'pop_dense', '% of people'),
	metric('Population density', 'Density and street connectivity', 'pop_per_sqkm', 'people per km²'),
	metric('City area', 'City profile', 'region_area_sqkm', 'km²'),
	metric('City population', 'City profile', 'region_population', 'people')
];

// The 25-city quartiles the spatial report draws.
const CONV = { p25: 28.66, p50: 40.09, p75: 48.15 };
const TRANSIT = { p25: 63.15, p50: 86.45, p75: 91.4 };

const FIGURES = [
	{ slug: 'pop_conv', value: 64.89, reference: CONV },
	{ slug: 'pop_pct_access_500m_pt_any_score', value: 77.12, reference: TRANSIT },
	{ slug: 'pop_daily', value: 2.07 },
	{ slug: 'pop_dense', value: 65.16 },
	{ slug: 'pop_per_sqkm', value: 737 },
	{ slug: 'region_area_sqkm', value: 260.65 },
	{ slug: 'region_population', value: 192_013 }
];

test('the boxes follow the catalog, with public transport split out right after access', () => {
	const sections = citySections(CATALOG, FIGURES);
	expect(sections.map((section) => [section.topic, section.label])).toEqual([
		['access', 'Access to destinations'],
		['public_transport', 'Public transport'],
		['walkability', 'Walkability']
	]);
	expect(sections[0].tiles.map((tile) => tile.label)).toEqual([
		'Access to a convenience store',
		'Daily living amenities nearby'
	]);
	// The card states the city's own facts;
	expect(sections[1].tiles.map((tile) => tile.label)).toEqual(['Access to any public transport']);
	expect(sections[2].tiles.map((tile) => tile.label)).toEqual(['Dense enough for walking']);
	expect(citySections(CATALOG, [])).toEqual([]);
	expect(topicIcon('public_transport')).not.toBe(topicIcon('unknown'));
});

test('a hidden metric leaves the boxes; the card keeps its facts unless they are off', () => {
	const choose = (slug: string, display: ProjectMetric['display']) =>
		CATALOG.map((m) => (m.key === slug ? { ...m, display } : m));
	const hidden = choose('pop_dense', 'hidden');
	expect(citySections(hidden, FIGURES).map((section) => section.topic)).toEqual([
		'access',
		'public_transport'
	]);
	const facts = (catalog: ProjectMetric[]) => cityFacts(catalog, FIGURES).map((f) => f.slug);
	expect(facts(choose('region_population', 'hidden'))).toContain('region_population');
	expect(facts(choose('region_population', 'off'))).not.toContain('region_population');
	const allHidden = CATALOG.map((m) => ({ ...m, display: 'hidden' as const }));
	expect(citySections(allHidden, FIGURES)).toEqual([]);
});

test('topics are known by key, whatever language their heading is in', () => {
	const spanish = CATALOG.map((m) => ({ ...m, topic_label: `(es) ${m.topic_label}` }));
	expect(citySections(spanish, FIGURES).map((section) => section.topic)).toEqual([
		'access',
		'public_transport',
		'walkability'
	]);
});

test('the card states the city itself, in a fixed order, skipping what it lacks', () => {
	expect(cityFacts(CATALOG, FIGURES).map((fact) => [fact.label, fact.unit])).toEqual([
		['City population', 'people'],
		['City area', 'km²'],
		['Population density', 'people per km²']
	]);
});

test('each figure is one line: its name, ⓘ, the value, and a bar with the 25-city mark', async () => {
	const screen = await render(CitySummary, {
		sections: citySections(CATALOG, FIGURES),
		computedAt: '2026-10-11T12:00:00Z'
	});

	await expect.element(screen.getByRole('heading', { name: 'City summary' })).toBeVisible();
	await expect.element(screen.getByText('Computed Oct 11, 2026')).toBeVisible();
	const access = screen.getByRole('list', { name: 'Access to destinations' });
	await expect.element(access.getByText('64.9%')).toBeVisible();
	await expect
		.element(screen.getByRole('img', { name: '64.9%, against a 25-city median of 40.1%' }))
		.toBeInTheDocument();
	await expect.element(access.getByText('amenities nearby (0 to 3)')).toBeVisible();
	// The median is a mark, not a column: no number beside the city's own.
	expect(access.getByText('40.1%', { exact: true }).query()).toBeNull();
	// No band of the middle half, no quartile words, no grade colours.
	expect(screen.getByText(/middle half|quarter/i).query()).toBeNull();
	expect(document.querySelectorAll('[class*="orange"]')).toHaveLength(0);
	// No summary sentence under a name: it is behind ⓘ.
	expect(screen.getByText('What Access to a convenience store measures.').query()).toBeNull();
	expect(screen.getByTestId('indicator-about').elements()).toHaveLength(4);
	// Without a timetable link, nothing is said about one.
	expect(screen.getByText(/timetable feed/).query()).toBeNull();
});

test('the 25-city mark is a control that carries its value', async () => {
	// Showing the tooltip on hover and focus is CSS (`group-hover`, `group-focus-visible`),
	// which this harness does not load; the journey is checked in a real build.
	const screen = await render(CitySummary, { sections: citySections(CATALOG, FIGURES) });

	const mark = screen.getByRole('button', { name: '25-city median: 40.1%' });
	await expect.element(mark).toBeInTheDocument();
	await expect.element(mark.getByTestId('median-tip')).toHaveTextContent('25-city median: 40.1%');
	// One mark per referenced share; a share without a reference has none.
	expect(screen.getByRole('button', { name: /^25-city median/ }).elements()).toHaveLength(2);
});

test('ⓘ explains a figure as the Analysis legend does', async () => {
	const screen = await render(CitySummary, { sections: citySections(CATALOG, FIGURES) });

	await screen.getByRole('button', { name: 'About Dense enough for walking' }).click();
	await expect.element(screen.getByText('What Dense enough for walking measures.')).toBeVisible();
	await expect.element(screen.getByText('% of people · Whole city')).toBeVisible();
	await expect.element(screen.getByText(BASIS)).toBeVisible();
});

test('a project without a timetable feed is told where to add one', async () => {
	const screen = await render(CitySummary, {
		sections: citySections(CATALOG, FIGURES),
		timetableHref: '/projects/p1/settings/gtfs'
	});

	const transit = screen.getByRole('region', { name: 'Public transport' });
	await expect.element(transit.getByText(/need a timetable feed \(GTFS\)/)).toBeVisible();
	await expect
		.element(transit.getByRole('link', { name: 'Add a timetable feed' }))
		.toHaveAttribute('href', '/projects/p1/settings/gtfs');
});

test('while data preparation withholds the results, the boxes hold their place', async () => {
	const screen = await render(CitySummary, { sections: [], run: 'preparing' });

	await expect.element(screen.getByText('Being prepared')).toBeVisible();
	await expect
		.element(screen.getByText("The city's results come back here as soon as the data is prepared."))
		.toBeVisible();
	expect(document.querySelectorAll('[data-slot="skeleton"]').length).toBeGreaterThan(0);
	expect(screen.getByRole('list').query()).toBeNull();
});

test('during the rest of a run the previous results show, marked as being updated', async () => {
	const screen = await render(CitySummary, {
		sections: citySections(CATALOG, FIGURES),
		computedAt: '2026-10-11T12:00:00Z',
		run: 'updating'
	});

	await expect.element(screen.getByText('Computed Oct 11, 2026')).toBeVisible();
	await expect.element(screen.getByText('Being updated')).toBeVisible();
	await expect
		.element(screen.getByRole('list', { name: 'Access to destinations' }).getByText('64.9%'))
		.toBeVisible();
	expect(document.querySelectorAll('[data-slot="skeleton"]')).toHaveLength(0);
});

test("a figure's own basis note, set by the project's methodology, wins over the catalog's", () => {
	const mixed = 'The map and the city share use different points.';
	const [access] = citySections(CATALOG, [
		{ ...FIGURES[0], basis_note: mixed },
		...FIGURES.slice(1)
	]);
	expect(access.tiles[0].basis).toBe(mixed);
	expect(access.tiles[1].basis).toBe(BASIS);
});
