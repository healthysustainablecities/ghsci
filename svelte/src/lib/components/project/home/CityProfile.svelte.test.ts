import { render } from 'vitest-browser-svelte';
import { expect, test } from 'vitest';
import CityProfile from './CityProfile.svelte';
import { HEADLINES, headlineRows, minutes, visibleFigures } from './profile.js';
import type { ProjectMetric } from '#lib/api/metrics.js';
import type { WorkspaceReports } from '#lib/api/workspace.js';

const REFERENCE = { p25: 63.15, p50: 86.45, p75: 91.4 };
const FIGURES = [
	{ slug: 'region_population', value: 192_013.4 },
	{ slug: 'region_area_sqkm', value: 260.65 },
	{ slug: 'pop_per_sqkm', value: 736.68 },
	// Out of the page's order, which is HEADLINES'.
	{ slug: 'pop_pct_urban_heat_guhvi_class_5_most_vulnerable', value: 12.04 },
	{ slug: 'pop_pct_access_500m_pt_any_score', value: 77.12, reference: REFERENCE },
	{ slug: 'pop_pct_access_500m_pt_gtfs_freq_20_score', value: 41.5, reference: REFERENCE },
	{ slug: 'pop_pct_nh_population_density_meets_threshold', value: 65.16 },
	{ slug: 'pop_pct_access_500m_large_public_green_space_score', value: 55 },
	{ slug: 'pop_pct_access_500m_convenience_score', value: 64.89 }
];
const LABELS = [
	'500 m walk to any transport stop',
	'500 m walk to a stop with service ≤ 20 min',
	'Neighbourhood meets density benchmark',
	'500 m walk to a large green space',
	'Most heat-vulnerable areas'
];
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
	projectId: 'p1',
	name: 'Parma',
	figures: FIGURES,
	computedAt: '2026-10-11T12:00:00Z',
	reports,
	dataHref: '/projects/p1/data',
	analysisHref: '/projects/p1/analysis'
};
const terms = () => [...document.querySelectorAll('dt')].map((dt) => dt.textContent?.trim());
const values = () => [...document.querySelectorAll('dd')].map((dd) => dd.textContent?.trim());

test('the city, its facts, and the five headline shares in their order', async () => {
	const screen = await render(CityProfile, props);

	await expect.element(screen.getByRole('heading', { level: 1, name: 'Parma' })).toBeVisible();
	await expect.element(screen.getByText('City profile · results of Oct 11, 2026')).toBeVisible();
	await expect
		.element(screen.getByRole('link', { name: 'Study area and data dates' }))
		.toHaveAttribute('href', '/projects/p1/data');
	await expect.element(screen.getByRole('heading', { name: 'Share of residents' })).toBeVisible();
	expect(terms()).toEqual(['residents (estimate)', 'study area', 'residents per km²', ...LABELS]);
	expect(values()).toEqual([
		'192,013',
		'261 km²',
		'737',
		'77.1%',
		'41.5%',
		'65.2%',
		'55.0%',
		'12.0%'
	]);
});

test('a figure the project has not computed has no row', async () => {
	await render(CityProfile, {
		...props,
		figures: FIGURES.filter((figure) => !/freq_20|guhvi/.test(figure.slug))
	});
	expect(terms().slice(3)).toEqual([LABELS[0], LABELS[2], LABELS[3]]);
});

test('no 25-city reference, though the figures carry one', async () => {
	await render(CityProfile, props);
	expect(document.body.textContent).not.toMatch(/median|25[- ]cit|reference/i);
	expect(document.body.textContent).not.toContain('86.4');
});

test('share, report and Analysis; Analysis is the next action unless a banner has one', async () => {
	const screen = await render(CityProfile, props);
	await expect.element(screen.getByRole('button', { name: 'Share city card' })).toBeVisible();
	await expect
		.element(screen.getByRole('button', { name: 'Full spatial report (PDF)' }))
		.toBeVisible();
	const analysis = screen.getByRole('link', { name: 'Explore in Analysis' });
	await expect.element(analysis).toHaveAttribute('href', '/projects/p1/analysis');
	await expect.element(analysis).toHaveAttribute('data-role', 'next-action');

	await screen.rerender({ nextAction: false, reports: null });
	await expect.element(analysis).not.toHaveAttribute('data-role');
	expect(screen.getByRole('button', { name: /report/i }).query()).toBeNull();
});

test('while the figures are read their places are held', async () => {
	const screen = await render(CityProfile, {
		...props,
		figures: [],
		computedAt: null,
		pending: true
	});
	await expect.element(screen.getByRole('heading', { level: 1, name: 'Parma' })).toBeVisible();
	await expect.element(screen.getByText('City profile', { exact: true })).toBeVisible();
	expect(document.querySelectorAll('[data-slot="skeleton"]').length).toBeGreaterThan(5);
	// A card or a report cannot be made of results that are not there to read.
	expect(screen.getByRole('button').query()).toBeNull();
});

test('minutes are metres at 80 m a minute, rounded', () => {
	expect(minutes(38)).toBe('<1 min');
	expect(minutes(79)).toBe('<1 min');
	expect(minutes(80)).toBe('1 min');
	expect(minutes(889)).toBe('11 min');
});

test('a hidden metric leaves the headlines but not the facts; an off one leaves both', () => {
	const metric = (slug: string, display: ProjectMetric['display']) =>
		({ key: slug, display, grains: [{ grain: 'region', slug }] }) as ProjectMetric;
	const transit = HEADLINES[0].slug;
	const shown = visibleFigures(
		[
			metric(transit, 'hidden'),
			metric(HEADLINES[2].slug, 'off'),
			metric('region_population', 'hidden'),
			metric('region_area_sqkm', 'off')
		],
		FIGURES
	).map((figure) => figure.slug);
	expect(shown).not.toContain(transit);
	expect(shown).not.toContain(HEADLINES[2].slug);
	expect(shown).toContain('region_population');
	expect(shown).not.toContain('region_area_sqkm');
	expect(headlineRows(FIGURES).map((row) => row.slug)).toEqual(HEADLINES.map((h) => h.slug));
});

test('an access share names the walk it was scored with', async () => {
	const walked = (distances_m: number[], gradual = false) => ({
		...props,
		figures: [
			{ slug: 'pop_pct_access_500m_pt_any_score', value: 60, walk: { distances_m, gradual } }
		]
	});
	const screen = await render(CityProfile, walked([800]));
	expect(terms()).toEqual(['800 m walk to any transport stop']);
	await screen.rerender(walked([400, 500]));
	expect(terms()).toEqual(['400 m or 500 m walk to any transport stop']);
	await screen.rerender(walked([500], true));
	expect(terms()).toEqual([
		'500 m walk to any transport stop (average of a gradual score, one half at that distance)'
	]);
});
