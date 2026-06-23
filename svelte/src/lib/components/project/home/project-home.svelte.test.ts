import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';

vi.mock('$lib/components/widgets/MapPreview.svelte', async () => ({
	default: (await import('$lib/test/MapPreviewStub.svelte')).default
}));

import ProjectDetailsSummary from './ProjectDetailsSummary.svelte';
import ProjectHomeHeader from './ProjectHomeHeader.svelte';
import ProjectReadinessBanner from './ProjectReadinessBanner.svelte';
import ProjectRegionPreview from './ProjectRegionPreview.svelte';
import ProjectStatusCards from './ProjectStatusCards.svelte';
import type { ProjectReadiness } from '$lib/settings/readiness';

test('project home header renders compact identity, metadata and primary action', async () => {
	const onswitch = vi.fn();
	const screen = render(ProjectHomeHeader, {
		name: 'Las Palmas',
		description: 'Example project',
		meta: [{ label: 'Bounding box' }, { label: 'ES', mono: true }, { label: '2026', mono: true }],
		onswitch
	});

	await expect.element(screen.getByRole('heading', { name: 'Las Palmas' })).toBeInTheDocument();
	await expect.element(screen.getByText(/^ES$/)).toBeInTheDocument();
	await expect.element(screen.getByRole('link', { name: /view results/i })).not.toBeInTheDocument();
	await expect
		.element(screen.getByRole('link', { name: /settings/i }))
		.toHaveAttribute('href', '/settings/general');
	await screen.getByRole('button', { name: 'Switch project' }).click();
	expect(onswitch).toHaveBeenCalledOnce();
});

test('readiness banner points to the first missing settings section', async () => {
	const readiness = {
		complete: false,
		completedRequiredCount: 3,
		requiredCount: 4,
		firstMissingHref: '/settings/region'
	} as ProjectReadiness;
	const screen = render(ProjectReadinessBanner, { readiness });

	await expect.element(screen.getByRole('alert')).toHaveTextContent('Setup incomplete');
	await expect
		.element(screen.getByRole('link', { name: 'Continue setup' }))
		.toHaveAttribute('href', '/settings/region');
});

test('status cards render a view link, a start button, and fire onstart', async () => {
	const onstart = vi.fn();
	const screen = render(ProjectStatusCards, {
		mapStatus: {
			status: 'Ready',
			statusDot: 'bg-emerald-500',
			detail: '7 map layers',
			progress: null,
			action: { mode: 'link', label: 'View map', href: '/explore' }
		},
		indicatorStatus: {
			status: 'Not computed',
			statusDot: 'bg-muted-foreground',
			detail: 'Compute to see results',
			progress: null,
			action: { mode: 'start', label: 'Compute indicators' }
		},
		onstart
	});

	// A `link` action is an anchor to the section; a `start` action is a button.
	await expect
		.element(screen.getByRole('link', { name: /view map/i }))
		.toHaveAttribute('href', '/explore');
	await screen.getByRole('button', { name: 'Compute indicators' }).click();
	expect(onstart).toHaveBeenCalledOnce();
});

test('status card hint action renders static text, not an interactive control', async () => {
	const onstart = vi.fn();
	const screen = render(ProjectStatusCards, {
		mapStatus: {
			status: 'Building…',
			statusDot: 'bg-amber-500',
			detail: '3 of 8 steps',
			progress: 38,
			action: { mode: 'link', label: 'View progress', href: '/explore' }
		},
		indicatorStatus: {
			status: 'Waiting for map layers',
			statusDot: 'bg-muted-foreground',
			detail: 'Build map layers first',
			progress: null,
			action: { mode: 'hint', label: 'Build map layers first' }
		},
		onstart
	});

	await expect.element(screen.getByText('Waiting for map layers')).toBeInTheDocument();
	await expect
		.element(screen.getByRole('button', { name: /build map layers/i }))
		.not.toBeInTheDocument();
});

test('project details stay secondary and do not expose codenames', async () => {
	const screen = render(ProjectDetailsSummary, {
		items: [
			{ label: 'Region', value: 'Bounding box' },
			{ label: 'Country', value: 'ES', mono: true },
			{ label: 'Target year', value: '2026' }
		]
	});

	await expect
		.element(screen.getByRole('heading', { name: 'Project details' }))
		.toBeInTheDocument();
	expect(screen.getByText('Region').element().closest('.rounded-lg')).toBeNull();
	await expect.element(screen.getByText(/codename/i)).not.toBeInTheDocument();
});

test('region preview reuses the shared map preview in compact sizing', async () => {
	const screen = render(ProjectRegionPreview, {
		regionGeometry: { type: 'Point', coordinates: [0, 0] },
		bufferGeometry: null,
		bbox: [0, 0, 1, 1],
		loading: false
	});

	await expect.element(screen.getByTestId('map-stub')).toHaveClass(/h-52/);
	await expect
		.element(screen.getByTestId('map-stub'))
		.toHaveAttribute('data-attribution', 'hidden');
	await expect.element(screen.getByTestId('map-stub')).toHaveAttribute('data-interactive', 'false');
	await expect
		.element(screen.getByRole('link', { name: /edit region/i }))
		.toHaveAttribute('href', '/settings/region');
});
