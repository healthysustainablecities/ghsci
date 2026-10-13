import { createRawSnippet } from 'svelte';
import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';

vi.mock('#lib/components/widgets/MapPreview.svelte', async () => ({
	default: (await import('#lib/test/MapPreviewStub.svelte')).default
}));

import ProjectOverviewHero from './ProjectOverviewHero.svelte';
import ProjectPlaceCard from './ProjectPlaceCard.svelte';
import type { CityTile } from './citySummary.js';
import ProjectRegionPreview from './ProjectRegionPreview.svelte';
import ProjectStateBlock from './ProjectStateBlock.svelte';

const action = { label: 'Explore results', href: '/projects/p1/analysis' };
const card = createRawSnippet(() => ({ render: () => '<p>The project card</p>' }));

test('region preview reuses the shared map preview in compact sizing', async () => {
	const screen = await render(ProjectRegionPreview, {
		regionGeometry: { type: 'Point', coordinates: [0, 0] },
		bufferGeometry: null,
		bbox: [0, 0, 1, 1],
		loading: false
	});

	await expect.element(screen.getByTestId('map-stub')).toHaveClass(/h-52/);
	await expect.element(screen.getByTestId('map-stub')).toHaveAttribute('data-interactive', 'false');
	// Its edit link lives in the project card; a corner button would sit under it.
	expect(screen.getByRole('link').query()).toBeNull();
});

test('the hero is the study area, with the project card over it', async () => {
	const screen = await render(ProjectOverviewHero, {
		hasRegion: true,
		regionGeometry: { type: 'Point', coordinates: [0, 0] },
		bbox: [0, 0, 1, 1],
		children: card
	});

	await expect.element(screen.getByText('The project card')).toBeInTheDocument();
	// The map fills the hero rather than the 208px strip it used to be.
	await expect.element(screen.getByTestId('map-stub')).toHaveClass(/h-full/);
});

test('with no study area the hero holds its height instead of showing a world view', async () => {
	const screen = await render(ProjectOverviewHero, { hasRegion: false, children: card });

	await expect.element(screen.getByText('No study area yet')).toBeInTheDocument();
	expect(screen.getByTestId('map-stub').query()).toBeNull();
	// Same box either way — choosing a region must not shift the page.
	const panel = document.querySelector('section[aria-label="Study area"] > div');
	expect(panel?.className).toMatch(/min-h-\[320px\]/);
});

test('the card states identity, condition and exactly one next action', async () => {
	const screen = await render(ProjectPlaceCard, {
		name: 'Las Palmas',
		meta: ['Las Palmas de Gran Canaria', 'ES', '2026', '102 km²'],
		condition: 'ok',
		conditionLabel: 'Up to date',
		action,
		editHref: '/projects/p1/settings/region'
	});

	await expect.element(screen.getByRole('heading', { name: 'Las Palmas' })).toBeInTheDocument();
	await expect.element(screen.getByText('102 km²')).toBeInTheDocument();
	await expect.element(screen.getByText('Up to date')).toBeInTheDocument();
	await expect
		.element(screen.getByRole('link', { name: /explore results/i }))
		.toHaveAttribute('href', '/projects/p1/analysis');
	// Project-scoped: a bare '/settings/region' is a route this app has never had.
	await expect
		.element(screen.getByRole('link', { name: /edit region/i }))
		.toHaveAttribute('href', '/projects/p1/settings/region');
	// The governing rule, as a count: one way forward per screen.
	expect(document.querySelectorAll('[data-role="next-action"]')).toHaveLength(1);
	// Compare, report and share wait for results.
	expect(screen.getByRole('link', { name: 'Compare' }).query()).toBeNull();
});

// An empty condition means the state query has not answered. Rendering a dot and
// a confident word there is a claim, not a report — and it is exactly what the
// page did while the API was unreachable, cheerfully saying "Not run" about a
// project with 55 computed indicators.
test('the card shows no condition until it has one', async () => {
	const screen = await render(ProjectPlaceCard, {
		name: 'Las Palmas',
		meta: ['ES', '2026'],
		condition: 'none',
		conditionLabel: '',
		action: { label: 'Open analysis', href: '/projects/p1/analysis' },
		editHref: '/projects/p1/settings/region'
	});

	await expect.element(screen.getByRole('heading', { name: 'Las Palmas' })).toBeInTheDocument();
	expect(screen.getByText('Not run').query()).toBeNull();
	expect(screen.getByText('Up to date').query()).toBeNull();
});

test('with results the card states the city itself, then the actions', async () => {
	const fact = (key: string, label: string, value: number, unit: string) =>
		({ key, slug: key, label, value, unit }) as CityTile;
	const screen = await render(ProjectPlaceCard, {
		name: 'Parma',
		condition: 'ok',
		conditionLabel: 'Up to date',
		action,
		editHref: '/projects/p1/settings/region',
		facts: [
			fact('region_population', 'City population', 192_013, 'people'),
			fact('region_area_sqkm', 'City area', 260.65, 'km²'),
			fact('pop_per_sqkm', 'Population density', 736.68, 'people per km²')
		],
		links: [
			{ label: '6 map layers', href: '/projects/p1/data' },
			{ label: '58 indicators', href: '/projects/p1/analysis' }
		],
		project: { projectId: 'p1', name: 'Parma' }
	});

	await expect.element(screen.getByText('192,013')).toBeInTheDocument();
	await expect.element(screen.getByText('261')).toBeInTheDocument();
	await expect.element(screen.getByText('people per km²')).toBeInTheDocument();
	// No results on the card: they are the city summary's, below it.
	expect(screen.getByText(/quarter|median|reference cities/i).query()).toBeNull();
	await expect
		.element(screen.getByRole('link', { name: '6 map layers' }))
		.toHaveAttribute('href', '/projects/p1/data');
	await expect
		.element(screen.getByRole('link', { name: 'Compare' }))
		.toHaveAttribute('href', '/compare?projects=p1');
	expect(document.querySelectorAll('[data-role="next-action"]')).toHaveLength(1);
});

test('facts that data preparation withholds keep their place on the card', async () => {
	const screen = await render(ProjectPlaceCard, {
		name: 'Parma',
		condition: 'busy',
		conditionLabel: 'Running',
		action,
		editHref: '/projects/p1/settings/region',
		factsPending: true
	});

	expect(document.querySelectorAll('[data-slot="skeleton"]')).toHaveLength(8);
	expect(screen.getByText('City population').query()).toBeNull();
});

test('the state block summarises both outputs at a glance', async () => {
	const screen = await render(ProjectStateBlock, {
		title: 'Results are up to date',
		stages: [
			{
				label: 'Prepared data',
				status: 'Up to date',
				detail: '7 map layers',
				href: '/projects/p1/data',
				condition: 'ok'
			},
			{
				label: 'Indicators',
				status: 'Out of date',
				detail: '12 of 55',
				href: '/projects/p1/analysis',
				condition: 'attention'
			}
		]
	});

	await expect.element(screen.getByText('7 map layers')).toBeInTheDocument();
	await expect.element(screen.getByText('12 of 55')).toBeInTheDocument();
	// Both stages read from the ONE shared vocabulary, so a status word here can
	// never disagree with the same fact on the workflow bar.
	await expect.element(screen.getByText('Out of date')).toBeInTheDocument();
	await expect
		.element(screen.getByRole('link', { name: /prepared data/i }))
		.toHaveAttribute('href', '/projects/p1/data');
});

test('the state block explains why results went out of date', async () => {
	const screen = await render(ProjectStateBlock, {
		title: 'Results are out of date',
		detail: 'Analysis shows which phases need to run again.',
		reasons: ['The study area changed', 'The population data was updated']
	});

	await expect
		.element(screen.getByRole('heading', { name: 'Results are out of date' }))
		.toBeInTheDocument();
	await expect.element(screen.getByText('The study area changed')).toBeInTheDocument();
	await expect.element(screen.getByText('The population data was updated')).toBeInTheDocument();
});

test('the state block lists setup steps and marks the next one', async () => {
	const screen = await render(ProjectStateBlock, {
		title: 'Set up the project',
		note: '1 of 4 required sections complete',
		steps: [
			{
				id: 'general',
				label: 'Project basics',
				desc: 'Name, country, and target year.',
				href: '/projects/p1/settings/general',
				done: true,
				next: false
			},
			{
				id: 'region',
				label: 'Study region',
				desc: 'Define the urban area to analyse.',
				href: '/projects/p1/settings/region',
				done: false,
				next: true
			}
		]
	});

	await expect.element(screen.getByText('1 of 4 required sections complete')).toBeInTheDocument();
	await expect
		.element(screen.getByRole('link', { name: /study region/i }))
		.toHaveAttribute('aria-current', 'step');
	// Every href is absolute and project-scoped — the relative-href bug rendered
	// happily at this tier and only 404'd once a router resolved it.
	for (const link of document.querySelectorAll('[data-testid="project-state"] a')) {
		expect(link.getAttribute('href')).toMatch(/^\/projects\/p1\//);
	}
});

// The Overview states; Analysis acts. No run control, and no progress bar with a
// second denominator to disagree with the workflow bar's.
test('the state block neither runs work nor re-reports progress', async () => {
	const screen = await render(ProjectStateBlock, {
		title: 'Computing indicators',
		detail: 'The workflow continues in the background.',
		note: '12 of 34 tasks · 35%'
	});

	await expect.element(screen.getByText('12 of 34 tasks · 35%')).toBeInTheDocument();
	expect(document.querySelectorAll('[role="progressbar"]')).toHaveLength(0);
	expect(screen.getByRole('button').query()).toBeNull();
});
