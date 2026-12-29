import { QueryClient } from '@tanstack/svelte-query';
import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import baseline from '../../../../../../../tests/fixtures/project_config_schema_baseline.json';

const { upload } = vi.hoisted(() => ({ upload: vi.fn() }));
vi.mock('#lib/api/uploads.js', async (original) => ({
	...(await original<Record<string, unknown>>()),
	uploadFile: upload
}));
vi.mock('#lib/api/client.js', () => ({
	api: {
		POST: vi.fn().mockResolvedValue({ data: undefined, error: undefined }),
		PUT: vi.fn().mockResolvedValue({ error: undefined }),
		GET: vi.fn().mockImplementation((path: string) =>
			Promise.resolve({
				data:
					path === '/api/v1/config/schema'
						? baseline
						: path === '/api/v1/uploads/profiles'
							? {
									population_raster: { accept: '.tif', max_size_bytes: 1e9 },
									osm_pbf: { accept: '.pbf', max_size_bytes: 1e9 }
								}
							: undefined,
				error: undefined,
				response: { status: 200 }
			})
		)
	}
}));

import { projectStore } from '#lib/stores/project.svelte.js';
import { applyGrid, defaultProjectDraft } from '#lib/stores/project/defaults.js';
import Harness from '../SettingsPageTestHarness.svelte';
import Page from './+page.svelte';

const open = () => render(Harness, { page: Page, client: new QueryClient() });
type Screen = Awaited<ReturnType<typeof open>>;
const population = () => projectStore.config.sources.population;

async function send(screen: Screen, name: string, answer: Record<string, unknown> = {}) {
	upload.mockResolvedValue({
		path: `/uploads/u1/${name}`,
		filename: name,
		size_bytes: 4,
		...answer
	});
	await vi.waitFor(() => expect(document.querySelector('input[type="file"]')).not.toBeNull());
	const input = document.querySelector<HTMLInputElement>('input[type="file"]')!;
	const files = new DataTransfer();
	files.items.add(new File(['tiff'], name));
	input.files = files.files;
	input.dispatchEvent(new Event('change', { bubbles: true }));
	await expect.poll(() => upload.mock.calls.length).toBe(1);
}

beforeEach(() => {
	upload.mockReset();
	const config = defaultProjectDraft();
	applyGrid(config, 'legacy_grid');
	projectStore.id = 'p1';
	projectStore.config = { ...config, name: 'Turin' };
});

test('population is downloaded from the product chosen', async () => {
	const screen = await open();
	await screen.getByRole('radio', { name: 'GHS-POP' }).click();
	expect(population()).toMatchObject({
		preset: 'ghsl_ghs_pop_r2023a',
		params: { fetch: { provider: 'ghsl' } }
	});
	await screen.getByRole('radio', { name: 'WorldPop' }).click();
	expect(population()).toMatchObject({
		preset: 'worldpop_r2025a',
		params: { fetch: { provider: 'worldpop' } }
	});
});

test("a file of one's own is needed until it is there, and shows its name after", async () => {
	const screen = await open();
	await screen.getByRole('radio', { name: 'Your own file' }).first().click();
	await expect.element(screen.getByText('Needed before the next run.')).toBeVisible();
	await send(screen, 'people.tif');
	await expect.element(screen.getByText('people.tif')).toBeVisible();
	expect(population()).toMatchObject({
		params: { source_path: '/uploads/u1/people.tif' },
		original_filename: 'people.tif',
		size_bytes: 4
	});
	expect(population().params).not.toHaveProperty('fetch');
	await expect.element(screen.getByText('Needed before the next run.')).not.toBeInTheDocument();
});

test.each([
	['canonical', false],
	['legacy_grid', true]
] as const)('a file that does not fit the worldwide grid, on %s', async (grid, taken) => {
	applyGrid(projectStore.config, grid);
	projectStore.config.sources.population = {
		loader: 'raster_grid_loader',
		preset: 'ghs_pop_2023a',
		params: { source_path: '/uploads/u0/before.tif' },
		original_filename: 'before.tif'
	};
	const screen = await open();
	await expect.element(screen.getByText('before.tif')).toBeVisible();
	await send(screen, 'utm.tif', { fits_worldwide_grid: false });
	await expect
		.poll(() => population().params.source_path)
		.toBe(taken ? '/uploads/u1/utm.tif' : '/uploads/u0/before.tif');
	if (!taken) await expect.element(screen.getByText(/before\.tif.*still/i)).toBeVisible();
});

test('OpenStreetMap is downloaded, or an extract of its own', async () => {
	const screen = await open();
	await screen.getByRole('radio', { name: 'Your own file' }).nth(1).click();
	expect(projectStore.config.sources.osm?.params).toEqual({});
	await expect.element(screen.getByText('Needed before the next run.')).toBeVisible();
	await send(screen, 'turin.osm.pbf');
	await expect
		.poll(() => projectStore.config.sources.osm)
		.toMatchObject({
			params: { source_path: '/uploads/u1/turin.osm.pbf' },
			original_filename: 'turin.osm.pbf'
		});
	await screen.getByRole('radio', { name: 'Download from Geofabrik' }).click();
	expect(projectStore.config.sources.osm?.params).toEqual({ osm_extract_source: 'Geofabrik' });
	// The file is still there to go back to.
	await screen.getByRole('radio', { name: 'Your own file' }).nth(1).click();
	await expect.element(screen.getByText('turin.osm.pbf')).toBeVisible();
	expect(projectStore.config.sources.osm?.params).toEqual({
		source_path: '/uploads/u1/turin.osm.pbf'
	});
});

test('a population file is still there after a look at a download', async () => {
	const file = {
		loader: 'raster_grid_loader',
		preset: 'ghs_pop_2023a',
		params: { source_path: '/uploads/u0/mine.tif' },
		original_filename: 'mine.tif'
	};
	projectStore.config.sources.population = file;
	const screen = await open();
	await screen.getByRole('radio', { name: 'WorldPop' }).click();
	expect(population().params).not.toHaveProperty('source_path');
	await screen.getByRole('radio', { name: 'Your own file' }).first().click();
	expect(population()).toEqual(file);
});

test('a project file that gives both a file and a download shows the file, which the run reads', async () => {
	projectStore.config.sources.osm!.params = {
		source_path: '/data/turin.pbf',
		osm_extract_source: 'Geofabrik'
	};
	const screen = await open();
	await expect.element(screen.getByText('turin.pbf').first()).toBeVisible();
});
