import { createRawSnippet } from 'svelte';
import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';

vi.mock('#lib/components/widgets/MapPreview.svelte', async () => ({
	default: (await import('#lib/test/MapPreviewStub.svelte')).default
}));

import ProjectOverviewHero from './ProjectOverviewHero.svelte';
import ProjectPlaceCard from './ProjectPlaceCard.svelte';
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

test('the card states identity and exactly one next action', async () => {
	const screen = await render(ProjectPlaceCard, {
		name: 'Las Palmas',
		meta: ['Las Palmas de Gran Canaria', 'ES', '2026', '102 km²'],
		action,
		editHref: '/projects/p1/settings/study-area'
	});

	await expect.element(screen.getByRole('heading', { name: 'Las Palmas' })).toBeInTheDocument();
	await expect.element(screen.getByText('102 km²')).toBeInTheDocument();
	await expect
		.element(screen.getByRole('link', { name: /explore results/i }))
		.toHaveAttribute('href', '/projects/p1/analysis');
	// Project-scoped: a bare '/settings/study-area' is a route this app has never had.
	await expect
		.element(screen.getByRole('link', { name: /edit region/i }))
		.toHaveAttribute('href', '/projects/p1/settings/study-area');
	// The governing rule, as a count: one way forward per screen.
	expect(document.querySelectorAll('[data-role="next-action"]')).toHaveLength(1);
	// Compare, report and share wait for results.
	expect(screen.getByRole('link', { name: 'Compare' }).query()).toBeNull();
});

test('with results the card states the city itself, then the actions', async () => {
	const fact = (key: string, label: string, value: number, unit: string) => ({
		key,
		label,
		value,
		unit
	});
	const screen = await render(ProjectPlaceCard, {
		name: 'Parma',
		action,
		editHref: '/projects/p1/settings/study-area',
		facts: [
			fact('region_population', 'City population', 192_013, 'people'),
			fact('region_area_sqkm', 'City area', 260.65, 'km²'),
			fact('pop_per_sqkm', 'Population density', 736.68, 'people per km²')
		],
		links: [
			{ label: '6 map layers', href: '/projects/p1/data' },
			{ label: '58 indicators', href: '/projects/p1/analysis' }
		],
		compareId: 'p1'
	});

	await expect.element(screen.getByText('192,013')).toBeInTheDocument();
	await expect.element(screen.getByText('261')).toBeInTheDocument();
	await expect.element(screen.getByText('people per km²')).toBeInTheDocument();
	// No results on the card: they are the city profile's.
	expect(screen.getByText(/quarter|median|reference cities/i).query()).toBeNull();
	await expect
		.element(screen.getByRole('link', { name: '6 map layers' }))
		.toHaveAttribute('href', '/projects/p1/data');
	await expect
		.element(screen.getByRole('link', { name: 'Compare' }))
		.toHaveAttribute('href', '/compare?projects=p1');
	expect(document.querySelectorAll('[data-role="next-action"]')).toHaveLength(1);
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
				href: '/projects/p1/settings/project',
				done: true,
				next: false
			},
			{
				id: 'region',
				label: 'Study region',
				desc: 'Define the urban area to analyse.',
				href: '/projects/p1/settings/study-area',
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
