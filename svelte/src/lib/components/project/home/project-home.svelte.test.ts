import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';

vi.mock('#lib/components/widgets/MapPreview.svelte', async () => ({
	default: (await import('#lib/test/MapPreviewStub.svelte')).default
}));

import ProjectOverviewHero from './ProjectOverviewHero.svelte';
import ProjectRegionPreview from './ProjectRegionPreview.svelte';
import ProjectStateBlock from './ProjectStateBlock.svelte';

const action = { label: 'Explore results', href: '/projects/p1/analysis' };

test('region preview reuses the shared map preview in compact sizing', async () => {
	const screen = await render(ProjectRegionPreview, {
		regionGeometry: { type: 'Point', coordinates: [0, 0] },
		bufferGeometry: null,
		bbox: [0, 0, 1, 1],
		loading: false,
		editHref: '/projects/p1/settings/region'
	});

	await expect.element(screen.getByTestId('map-stub')).toHaveClass(/h-52/);
	// OpenFreeMap ships OSM attribution inside the style; 'hidden' removed it.
	await expect
		.element(screen.getByTestId('map-stub'))
		.toHaveAttribute('data-attribution', 'compact');
	await expect.element(screen.getByTestId('map-stub')).toHaveAttribute('data-interactive', 'false');
	// Project-scoped, and required: the old default was the bare '/settings/region',
	// a top-level route this app has never had.
	await expect
		.element(screen.getByRole('link', { name: /edit region/i }))
		.toHaveAttribute('href', '/projects/p1/settings/region');
});

test('the hero states identity, condition and exactly one next action', async () => {
	const screen = await render(ProjectOverviewHero, {
		name: 'Las Palmas',
		meta: ['Las Palmas de Gran Canaria', 'ES', '2026', '102 km²'],
		condition: 'ok',
		conditionLabel: 'Up to date',
		action,
		editHref: '/projects/p1/settings/region',
		hasRegion: true,
		regionGeometry: { type: 'Point', coordinates: [0, 0] },
		bbox: [0, 0, 1, 1]
	});

	await expect.element(screen.getByRole('heading', { name: 'Las Palmas' })).toBeInTheDocument();
	await expect.element(screen.getByText('102 km²')).toBeInTheDocument();
	await expect.element(screen.getByText('Up to date')).toBeInTheDocument();
	await expect
		.element(screen.getByRole('link', { name: /explore results/i }))
		.toHaveAttribute('href', '/projects/p1/analysis');
	// The governing rule, as a count: one way forward per screen.
	expect(document.querySelectorAll('[data-role="next-action"]')).toHaveLength(1);
	// The map fills the hero rather than the 208px strip it used to be.
	await expect.element(screen.getByTestId('map-stub')).toHaveClass(/h-full/);
});

test('with no study area the hero holds its height instead of showing a world view', async () => {
	const screen = await render(ProjectOverviewHero, {
		name: 'Untitled',
		meta: [],
		condition: 'none',
		conditionLabel: 'Not set up',
		action: { label: 'Define the study area', href: '/projects/p1/settings/region' },
		editHref: '/projects/p1/settings/region',
		hasRegion: false
	});

	await expect.element(screen.getByText('No study area yet')).toBeInTheDocument();
	expect(screen.getByTestId('map-stub').query()).toBeNull();
	// Same box either way — choosing a region must not shift the page.
	const panel = document.querySelector('section[aria-label="Study area"] > div');
	expect(panel?.className).toMatch(/min-h-\[320px\]/);
});

// An empty condition means the state query has not answered. Rendering a dot and
// a confident word there is a claim, not a report — and it is exactly what the
// page did while the API was unreachable, cheerfully saying "Not run" about a
// project with 55 computed indicators.
test('the hero shows no condition until it has one', async () => {
	const screen = await render(ProjectOverviewHero, {
		name: 'Las Palmas',
		meta: ['ES', '2026'],
		condition: 'none',
		conditionLabel: '',
		action: { label: 'Open analysis', href: '/projects/p1/analysis' },
		editHref: '/projects/p1/settings/region',
		hasRegion: false
	});

	await expect.element(screen.getByRole('heading', { name: 'Las Palmas' })).toBeInTheDocument();
	expect(screen.getByText('Not run').query()).toBeNull();
	expect(screen.getByText('Up to date').query()).toBeNull();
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
		reasons: ['The study area changed', 'The population source changed']
	});

	await expect
		.element(screen.getByRole('heading', { name: 'Results are out of date' }))
		.toBeInTheDocument();
	await expect.element(screen.getByText('The study area changed')).toBeInTheDocument();
	await expect.element(screen.getByText('The population source changed')).toBeInTheDocument();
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
