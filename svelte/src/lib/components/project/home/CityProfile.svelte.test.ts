import '../../../../app.css';
import { render } from 'vitest-browser-svelte';
import { createRawSnippet } from 'svelte';
import { beforeEach, expect, test } from 'vitest';
import { page } from 'vitest/browser';
import type { CityFigure } from '#lib/api/citySummary.js';
import type { ProjectMetric } from '#lib/api/metrics.js';
import type { WorkspaceReports } from '#lib/api/workspace.js';
import { defaultProjectDraft } from '#lib/stores/project/defaults.js';
import { FOUND } from '#lib/test/addressLookup.js';
import { metricsOf } from '#lib/test/topics.js';
import CityProfile from './CityProfile.svelte';
import { factTexts, minutes, visibleFigures } from './profile.js';
import { topicViews } from './topics.js';

const FOOD = 'pop_pct_access_500m_fresh_food_market_score';
const STOP = 'pop_pct_access_500m_pt_any_score';
const PARK = 'pop_pct_access_500m_public_open_space_large_score';
const DENSITY = 'pop_pct_nh_population_density_meets_threshold';
const INDEX = 'pop_walkability';
const HEAT = 'pop_pct_urban_heat_guhvi_class_5_most_vulnerable';
const SURFACE = 'pop_urban_heat_land_surface_temp_c';
const FIGURES: CityFigure[] = [
	{ slug: 'region_population', value: 192_013.4 },
	{ slug: 'region_area_sqkm', value: 260.65 },
	{ slug: STOP, value: 77.12, reference: { p25: 63.15, p50: 86.45, p75: 91.4 } },
	{ slug: FOOD, value: 56.35 },
	{ slug: PARK, value: 41.88 },
	{ slug: DENSITY, value: 65.16 },
	{ slug: HEAT, value: 12.4 }
];
const metric = (slug: string, display?: ProjectMetric['display']): ProjectMetric => ({
	...metricsOf([slug], display)[0],
	key: `key-${slug}`
});
const topics = topicViews({
	metrics: [FOOD, STOP, PARK, DENSITY, INDEX, HEAT].map((slug) => metric(slug)),
	figures: FIGURES,
	heatWindow: null,
	config: defaultProjectDraft(),
	outdated: false
});
/** Every entry of Access, of four headings. */
const TWELVE = [
	...[
		'fresh_food_market',
		'convenience',
		'pt_any',
		'pt_gtfs_freq_20',
		'public_open_space_any',
		'public_open_space_large',
		'restaurant',
		'cafe',
		'fast_food',
		'bar',
		'pub',
		'food_court'
	].map((key) => ({ slug: `pop_pct_access_500m_${key}_score`, value: 50 })),
	{ slug: DENSITY, value: 65.16 },
	{ slug: INDEX, value: 0.02 }
];
const twelve = topicViews({
	metrics: metricsOf(TWELVE.map(({ slug }) => slug)),
	figures: TWELVE,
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
beforeEach(() => page.viewport(1280, 800));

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
	for (const name of [/^Large public open space/, 'Walkability', 'Heat']) {
		await screen.getByRole('button', { name }).click();
		expect(top()).toBe(before);
	}
});

const list = () => document.querySelector<HTMLElement>('.rows')!;
const card = () => list().closest('section')!;
const headings = () => [...list().querySelectorAll('h2')].map((one) => one.textContent?.trim());

test('Access names its groups; the other topics have no headings', async () => {
	const screen = await render(CityProfile, props);
	expect(headings()).toEqual(['Food shops', 'Public transport', 'Open space']);
	await screen.getByRole('button', { name: 'Walkability' }).click();
	expect(headings()).toEqual([]);
});

test('what explains a figure is shown on demand', async () => {
	const about = createRawSnippet(() => ({ render: () => '<button>About the page</button>' }));
	const screen = await render(CityProfile, { ...props, about });
	const note = screen.getByText('Supermarket, grocer, bakery, butcher or market');
	expect(note.query()).toBeNull();
	expect(screen.getByRole('button', { name: 'About the page' }).query()).toBeNull();
	await screen.getByRole('button', { name: 'More information' }).click();
	await expect.element(note).toBeVisible();
	await expect.element(screen.getByRole('button', { name: 'About the page' })).toBeVisible();
});

test('the card has one size, and only its list scrolls', async () => {
	const screen = await render(CityProfile, { ...props, topics: twelve });
	const size = () => {
		const { top, height, width } = card().getBoundingClientRect();
		return { top, height, width };
	};
	const before = size();
	expect(before.height).toBe(592);
	expect(rows()).toHaveLength(12);
	expect(list().scrollHeight).toBeGreaterThan(list().clientHeight);
	expect(card().scrollHeight).toBe(card().clientHeight);
	await screen.getByRole('button', { name: 'Walkability' }).click();
	expect(rows()).toHaveLength(2);
	expect(size()).toEqual(before);
});

test('the heading of what is in view stays at the top of the list', async () => {
	await page.viewport(1280, 420);
	await render(CityProfile, { ...props, topics: twelve });
	list().scrollTop = list().scrollHeight;
	const last = [...list().querySelectorAll('h2')].at(-1)!;
	expect(last.textContent).toMatch('Eating out');
	const offset = last.getBoundingClientRect().top - list().getBoundingClientRect().top;
	expect(Math.abs(offset)).toBeLessThanOrEqual(1);
});

test('a new topic starts at its top', async () => {
	const screen = await render(CityProfile, { ...props, topics: twelve });
	list().scrollTop = 200;
	await screen.getByRole('button', { name: 'Walkability' }).click();
	await screen.getByRole('button', { name: 'Access', exact: true }).click();
	expect(list().scrollTop).toBe(0);
});

test('a map without a figure: its name alone, and Analysis opens on it', async () => {
	const screen = await render(CityProfile, {
		...props,
		topics: topicViews({
			metrics: [metric(INDEX)],
			figures: [{ slug: INDEX, value: 0.02 }],
			heatWindow: null,
			config: defaultProjectDraft(),
			outdated: false
		}),
		selected: INDEX
	});
	expect(rows()).toEqual(['Walkability index']);
	await expect
		.element(screen.getByTestId('statement'))
		.toMatchTextContent(/^Blue areas are more walkable/);
	await expect
		.element(screen.getByRole('link', { name: 'Explore results' }))
		.toHaveAttribute('href', `/projects/p1/analysis?metric=key-${INDEX}`);
});

test('a low window: two rows still show, and the card scrolls to its foot', async () => {
	await page.viewport(1280, 420);
	const screen = await render(CityProfile, { ...props, topics: twelve });
	const [row] = list().querySelectorAll('button');
	expect(list().clientHeight).toBeGreaterThanOrEqual(2 * row.offsetHeight);
	card().scrollTop = card().scrollHeight;
	const link = screen.getByRole('link', { name: 'Explore results' }).element();
	expect(link.getBoundingClientRect().bottom).toBeLessThanOrEqual(
		card().getBoundingClientRect().bottom
	);
});

test('on a phone the page scrolls, not the list', async () => {
	await page.viewport(375, 812);
	await render(CityProfile, { ...props, topics: twelve });
	expect(getComputedStyle(list()).overflowY).toBe('visible');
	expect(list().clientHeight).toBe(list().scrollHeight);
	expect(card().clientHeight).toBe(card().scrollHeight);
});

test('a long name wraps', async () => {
	const [access] = twelve;
	const [first, ...rest] = access.measures;
	const name = 'Regular public transport with a rather long name';
	await render(CityProfile, {
		...props,
		topics: [{ ...access, measures: [{ ...first, name }, ...rest] }]
	});
	const [row, next] = list().querySelectorAll('button');
	const words = [...row.querySelectorAll('span')].find((one) => one.textContent === name)!;
	expect(words.scrollWidth).toBeLessThanOrEqual(words.clientWidth);
	expect(words.offsetHeight).toBeGreaterThan(20);
	expect(row.offsetHeight).toBeGreaterThanOrEqual(words.offsetHeight);
	expect(row.getBoundingClientRect().bottom).toBeLessThanOrEqual(next.getBoundingClientRect().top);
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

test('report and Analysis; Analysis is the next action unless a banner has one', async () => {
	const screen = await render(CityProfile, props);
	await expect
		.element(screen.getByRole('button', { name: 'Full spatial report (PDF)' }))
		.toBeVisible();
	const analysis = screen.getByRole('link', { name: 'Explore results' });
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
		.element(screen.getByRole('link', { name: 'Explore results' }))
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

test('a hidden metric leaves the figures but not the facts', () => {
	const shown = visibleFigures(
		[metric(STOP, 'hidden'), metric(DENSITY, 'hidden'), metric('region_population', 'hidden')],
		FIGURES
	).map((figure) => figure.slug);
	expect(shown).toEqual(['region_population', 'region_area_sqkm', FOOD, PARK, HEAT]);
});
