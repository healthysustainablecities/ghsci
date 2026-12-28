import '../../../../app.css';
import { render } from 'vitest-browser-svelte';
import { beforeAll, expect, test } from 'vitest';
import { page } from 'vitest/browser';
import type { CityFigure } from '#lib/api/citySummary.js';
import type { ProjectMetric } from '#lib/api/metrics.js';
import type { WorkspaceReports } from '#lib/api/workspace.js';
import { defaultProjectDraft } from '#lib/stores/project/defaults.js';
import { FOUND } from '#lib/test/addressLookup.js';
import CityProfile from './CityProfile.svelte';
import { factTexts, minutes, visibleFigures } from './profile.js';
import { topicViews } from './topics.js';

const FOOD = 'pop_pct_access_500m_fresh_food_market_score';
const STOP = 'pop_pct_access_500m_pt_any_score';
const PARK = 'pop_pct_access_500m_public_open_space_large_score';
const DENSITY = 'pop_pct_nh_population_density_meets_threshold';
const HEAT = 'pop_pct_urban_heat_guhvi_class_5_most_vulnerable';
const SURFACE = 'pop_urban_heat_land_surface_temp_c';
const FIGURES: CityFigure[] = [
	{ slug: 'region_population', value: 192_013.4 },
	{ slug: 'region_area_sqkm', value: 260.65 },
	{ slug: STOP, value: 77.12, reference: { p25: 63.15, p50: 86.45, p75: 91.4 } },
	{ slug: FOOD, value: 56.35 },
	{ slug: PARK, value: 41.88 },
	{ slug: DENSITY, value: 65.16 }
];
const metric = (slug: string, display: ProjectMetric['display'] = 'shown') =>
	({ key: `key-${slug}`, display, grains: [{ grain: 'region', slug }] }) as ProjectMetric;
const topics = topicViews({
	metrics: [metric(FOOD), metric(HEAT)],
	figures: FIGURES,
	heatWindow: null,
	config: defaultProjectDraft(),
	outdated: false
});
const reports: WorkspaceReports = {
	status: 'available',
	items: [
		{
			report_id: 'r-en',
			name: 'Spatial indicators',
			language: 'en',
			format: 'pdf',
			download_url: '/api/v1/projects/p1/reports/r-en',
			view_url: '/api/v1/projects/p1/reports/r-en?view=true',
			completed_at: '2026-10-10T12:00:00Z'
		}
	]
};
const props = {
	name: 'Parma',
	facts: factTexts(FIGURES),
	topics,
	selected: FOOD as string | null,
	reports,
	analysisHref: '/projects/p1/analysis'
};
// The card over the map, not under it.
beforeAll(() => page.viewport(1280, 800));

const rows = () =>
	[...document.querySelectorAll('.rows button')].map((row) =>
		row.textContent?.replace(/\s+/g, ' ').trim()
	);

test('the city, its facts, its topics and the figures of the first', async () => {
	const screen = await render(CityProfile, props);
	await expect.element(screen.getByRole('heading', { level: 1, name: 'Parma' })).toBeVisible();
	await expect.element(screen.getByText('About 192,000 residents · 261 km²')).toBeVisible();
	await expect
		.element(screen.getByRole('button', { name: 'Access', exact: true }))
		.toHaveAttribute('aria-pressed', 'true');
	expect(rows()).toEqual([
		'Food market 56%',
		'Public transport stop 77%',
		'Large public open space 42%'
	]);
	await expect
		.element(screen.getByTestId('statement'))
		.toMatchTextContent(/56% of residents live within a 500 m walk of a food market/);
	// The 25-city reference is not for this page, though a figure carries one.
	expect(document.body.textContent).not.toMatch(/median|25[- ]cit|reference|86/i);
});

test('choosing a figure states it; choosing a topic states its first', async () => {
	const screen = await render(CityProfile, props);
	const statement = screen.getByTestId('statement');
	await screen.getByRole('button', { name: /^Public transport stop/ }).click();
	await expect.element(statement).toMatchTextContent(/77% of residents/);
	await screen.getByRole('button', { name: 'Walkability' }).click();
	await expect.element(statement).toMatchTextContent(/65% of residents have 5,700/);
	expect(rows()).toEqual(['Population density 65%']);
});

test('nothing below the choice moves with it', async () => {
	const screen = await render(CityProfile, props);
	const top = () =>
		document.querySelector('[data-role="next-action"]')!.getBoundingClientRect().top;
	const before = top();
	for (const name of [/^Large public open space/, 'Walkability', 'Green and heat']) {
		await screen.getByRole('button', { name }).click();
		expect(top()).toBe(before);
	}
});

test('a measure without a figure says so, and opens Analysis on nothing', async () => {
	const screen = await render(CityProfile, props);
	const analysis = screen.getByRole('link', { name: 'Explore in Analysis' });
	await expect
		.element(analysis)
		.toHaveAttribute('href', `/projects/p1/analysis?metric=key-${FOOD}`);
	await screen.getByRole('button', { name: 'Green and heat' }).click();
	expect(rows()).toEqual(['Heat vulnerability Not measured']);
	await expect
		.element(screen.getByTestId('statement'))
		.toMatchTextContent(/Heat vulnerability has not been measured in this project\./);
	await expect.element(analysis).toHaveAttribute('href', '/projects/p1/analysis');
});

test('dots draw the shares, and give way to the walks from an address', async () => {
	const screen = await render(CityProfile, props);
	expect(document.querySelectorAll('.dots')).toHaveLength(3);
	await screen.rerender({ walks: FOUND.rows });
	expect(document.querySelectorAll('.dots')).toHaveLength(0);
	expect(rows()).toEqual([
		'Food market Your walk 3 min 56%',
		'Public transport stop Your walk 2 min 77%',
		'Large public open space Your walk > 2 km 42%'
	]);
	// The search's own limit, to the metre, as the map's legend writes it.
	await screen.rerender({ walks: FOUND.rows.map((row) => ({ ...row, horizon_m: 1234 })) });
	expect(rows()[2]).toContain('> 1.234 km');
	// Another topic's figures are no walks: they keep their dots.
	await screen.getByRole('button', { name: 'Walkability' }).click();
	expect(document.querySelectorAll('.dots')).toHaveLength(1);
});

test('a topic of more than six measures ends in a link to the rest', async () => {
	const [access] = topics;
	const many = Array.from({ length: 8 }, (_, index) => ({
		...access.measures[0],
		slug: `m${index}`
	}));
	const screen = await render(CityProfile, {
		...props,
		topics: [{ ...access, measures: many }],
		selected: 'm0'
	});
	expect(rows()).toHaveLength(5);
	await expect.element(screen.getByRole('link', { name: '3 more in Analysis' })).toBeVisible();
});

test('report and Analysis; Analysis is the next action unless a banner has one', async () => {
	const screen = await render(CityProfile, props);
	await expect
		.element(screen.getByRole('button', { name: 'Full spatial report (PDF)' }))
		.toBeVisible();
	const analysis = screen.getByRole('link', { name: 'Explore in Analysis' });
	await expect.element(analysis).toHaveAttribute('data-role', 'next-action');

	await screen.rerender({ nextAction: false, reports: null });
	await expect.element(analysis).not.toHaveAttribute('data-role');
	expect(screen.getByRole('button', { name: /report/i }).query()).toBeNull();
});

test('a measure drawn from an input layer opens Analysis on that layer', async () => {
	const screen = await render(CityProfile, {
		...props,
		topics: topicViews({
			metrics: [metric(SURFACE)],
			figures: [{ slug: SURFACE, value: 31.4 }],
			heatWindow: null,
			config: defaultProjectDraft(),
			outdated: false
		}),
		selected: SURFACE
	});
	await expect
		.element(screen.getByRole('link', { name: 'Explore in Analysis' }))
		.toHaveAttribute('href', '/projects/p1/analysis?layer=heat_lst');
});

test('while the figures are read their places are held', async () => {
	const screen = await render(CityProfile, {
		...props,
		facts: [],
		topics: [],
		selected: null,
		pending: true
	});
	await expect.element(screen.getByRole('heading', { level: 1, name: 'Parma' })).toBeVisible();
	expect(document.querySelectorAll('[data-slot="skeleton"]').length).toBeGreaterThan(5);
	// A card or a report cannot be made of results that are not there to read.
	expect(screen.getByRole('button').query()).toBeNull();
});

test('minutes are metres at 80 m a minute, rounded', () => {
	expect([38, 79, 80, 889].map(minutes)).toEqual(['<1 min', '<1 min', '1 min', '11 min']);
});

test('a hidden metric leaves the figures but not the facts; an off one leaves both', () => {
	const shown = visibleFigures(
		[
			metric(STOP, 'hidden'),
			metric(DENSITY, 'off'),
			metric('region_population', 'hidden'),
			metric('region_area_sqkm', 'off')
		],
		FIGURES
	).map((figure) => figure.slug);
	expect(shown).toEqual(['region_population', FOOD, PARK]);
});
