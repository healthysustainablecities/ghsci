import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

const { get, post, pageState } = vi.hoisted(() => ({
	get: vi.fn(),
	post: vi.fn(),
	pageState: { url: new URL('http://localhost/projects/p1/settings/reset') }
}));
vi.mock('$app/navigation', () => ({ goto: vi.fn(), beforeNavigate: vi.fn() }));
vi.mock('$app/state', () => ({ page: pageState }));
vi.mock('#lib/api/client.js', () => ({
	// The store autosaves the draft `beforeEach` writes, one second later.
	api: { GET: get, PUT: vi.fn().mockResolvedValue({ error: undefined }), POST: post }
}));

import baseline from '../../../../../../../tests/fixtures/project_config_schema_baseline.json';
import Harness from '../SettingsPageTestHarness.svelte';
import ResetPage from './+page.svelte';
import { queryKeys } from '#lib/api/queryKeys.js';
import { projectStore } from '#lib/stores/project.svelte.js';
import { applyGrid, defaultProjectDraft } from '#lib/stores/project/defaults.js';

beforeEach(() => {
	projectStore.id = 'p1';
	projectStore.config = { ...defaultProjectDraft(), name: 'Turin', codename: 'it_turin_2026' };
});

test('a reset asks again whether the project has data, and which', async () => {
	get.mockImplementation((url: string) =>
		Promise.resolve({
			data: url.endsWith('/layers')
				? { has_data: true, layers: [] }
				: url === '/api/v1/config/schema'
					? baseline
					: undefined,
			response: { status: 200 }
		})
	);
	post.mockResolvedValue({ error: undefined });
	const client = new QueryClient();
	client.setQueryData(queryKeys.analysisState('p1'), { has_data: true });
	client.setQueryData(queryKeys.projectSources('p1'), { sources: [] });
	const screen = await render(Harness, { page: ResetPage, client });

	await screen.getByRole('button', { name: 'Delete data and results' }).click();
	const dialog = screen.getByRole('alertdialog');
	await dialog.getByRole('textbox').fill('Turin');
	await dialog.getByRole('button', { name: 'Delete data and results' }).click();
	await expect
		.poll(() => client.getQueryState(queryKeys.projectSources('p1'))?.isInvalidated)
		.toBe(true);
	expect(client.getQueryState(queryKeys.analysisState('p1'))?.isInvalidated).toBe(true);
});

test('the defaults come back, by name, and what the study is about stays', async () => {
	get.mockImplementation((url: string) =>
		Promise.resolve({ data: url === '/api/v1/config/schema' ? baseline : undefined })
	);
	const { config } = projectStore;
	applyGrid(config, 'canonical');
	const region = { kind: 'bounds' as const, bbox: [7.6, 45, 7.7, 45.1], buffer_m: 500 };
	const timetable = {
		loader: 'gtfs_loader',
		preset: null,
		metadata: { title: 'GTT', attribution: 'GTT', license: 'Unknown', citations: ['GTT'] }
	};
	const fetch = { provider: 'mobilitydatabase' as const, feed_id: 'mdb-1' };
	Object.assign(config, {
		description: 'Turin, 2026',
		region,
		metric_crs: { id: 'EPSG:32632' },
		green_space: { ndvi_threshold: 0.3 },
		indicators: { overrides: {}, display: { walkability: 'hidden' } }
	});
	config.sources.gtfs = [
		{ ...timetable, params: { fetch, representative_date: '20260919', service_days: ['saturday'] } }
	];
	const { population, osm } = $state.snapshot(config.sources);
	const screen = await render(Harness, { page: ResetPage, client: new QueryClient() });

	await screen.getByRole('button', { name: 'Restore default settings' }).click();
	const dialog = screen.getByRole('alertdialog');
	await expect
		.element(
			dialog.getByText(
				'These go back to their defaults: Buffer around the study area, Grid cell size, Day and hours, Greenness threshold (NDVI), Indicators shown.'
			)
		)
		.toBeVisible();
	await dialog.getByRole('button', { name: 'Restore default settings' }).click();
	await expect.element(screen.getByText('Default settings restored.')).toBeVisible();

	expect(projectStore.config).toMatchObject({
		name: 'Turin',
		description: 'Turin, 2026',
		metric_crs: { id: 'EPSG:32632' },
		region: { kind: 'bounds', bbox: region.bbox, buffer_m: 1600 },
		aggregation: { method: 'legacy_grid' },
		sources: { population, osm, gtfs: [{ ...timetable, params: { fetch } }] }
	});
	await expect
		.element(screen.getByRole('button', { name: 'Restore default settings' }))
		.toBeDisabled();
});
