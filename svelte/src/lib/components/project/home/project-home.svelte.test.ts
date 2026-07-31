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

test('the status card renders a start action and fires onstart', async () => {
	// ONE card. There used to be two — "Map layers" and "Indicators" — which put
	// GHSCI's internal two-run pipeline in front of the user as two commands.
	const onstart = vi.fn();
	const screen = render(ProjectStatusCards, {
		analysisStatus: {
			status: 'Not run yet',
			statusDot: 'bg-muted-foreground',
			detail: 'Run the analysis to build layers and compute indicators',
			progress: null,
			action: { mode: 'start', label: 'Run analysis' }
		},
		onstart
	});

	await screen.getByRole('button', { name: 'Run analysis' }).click();
	expect(onstart).toHaveBeenCalledOnce();
	// No phase-named command survives on this surface.
	expect(screen.getByRole('button', { name: /build map layers/i }).query()).toBeNull();
	expect(screen.getByRole('button', { name: /compute indicators/i }).query()).toBeNull();
});

test('a link action is an anchor, not a button', async () => {
	const screen = render(ProjectStatusCards, {
		analysisStatus: {
			status: 'Ready',
			statusDot: 'bg-emerald-500',
			detail: '14 of 14 indicators · 7 map layers',
			progress: null,
			action: { mode: 'link', label: 'View analysis', href: '/analysis' }
		},
		onstart: vi.fn()
	});

	await expect
		.element(screen.getByRole('link', { name: /view analysis/i }))
		.toHaveAttribute('href', '/analysis');
});

test('a running card names the phase as detail, not as a second status', async () => {
	// The phase survives in exactly one place: what the run is doing right now.
	const screen = render(ProjectStatusCards, {
		analysisStatus: {
			status: 'Running…',
			statusDot: 'bg-amber-500',
			detail: 'Building input layers · 3 of 8',
			progress: 38,
			action: { mode: 'link', label: 'View progress', href: '/analysis' }
		},
		onstart: vi.fn()
	});

	await expect.element(screen.getByText('Running…')).toBeInTheDocument();
	await expect.element(screen.getByText(/building input layers · 3 of 8/i)).toBeInTheDocument();
	// It is a detail line, never an action.
	expect(screen.getByRole('button', { name: /building input layers/i }).query()).toBeNull();
});

test('a hint action renders static text, not an interactive control', async () => {
	const screen = render(ProjectStatusCards, {
		analysisStatus: {
			status: 'Checking…',
			statusDot: 'bg-muted-foreground',
			detail: 'Checking project status…',
			progress: null,
			action: { mode: 'hint', label: 'Checking…' }
		},
		onstart: vi.fn()
	});

	await expect.element(screen.getByText('Checking project status…')).toBeInTheDocument();
	expect(screen.getByRole('button').query()).toBeNull();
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
