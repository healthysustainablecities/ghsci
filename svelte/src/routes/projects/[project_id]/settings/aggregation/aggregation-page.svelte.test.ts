// Settings › Aggregation: results by the grid or by the user's own areas. Areas can
// be chosen before there is a file (the config needs a path), so the choice lives on
// the page until a file is saved.
import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({
	api: { GET: get, POST: post, PUT: vi.fn().mockResolvedValue({ error: undefined }) }
}));
vi.mock('#lib/components/widgets/MapPreview.svelte', async () => ({
	default: (await import('#lib/test/MapPreviewStub.svelte')).default
}));

import Harness from '#lib/test/EditorQueryHarness.svelte';
import AggregationPage from './+page.svelte';
import { projectStore } from '#lib/stores/project.svelte.js';
import { defaultProjectDraft } from '#lib/stores/project/defaults.js';

const FILE = {
	path: '/uploads/u1/districts.gpkg',
	original_filename: 'districts.gpkg',
	name_column: 'NOMBRE'
};

beforeEach(() => {
	localStorage.clear();
	get.mockReset();
	post.mockReset();
	get.mockImplementation((path: string) =>
		Promise.resolve({
			data:
				path === '/api/v1/catalog/grids'
					? { items: [] }
					: { region_boundary: { accept: '.geojson,.gpkg', max_size_bytes: 200_000_000 } },
			error: undefined
		})
	);
	post.mockImplementation((path: string) =>
		Promise.resolve(
			path === '/api/v1/uploads'
				? {
						data: { path: FILE.path, filename: FILE.original_filename, size_bytes: 4 },
						error: undefined
					}
				: { data: undefined, error: { status: 400, detail: 'no' }, response: { status: 400 } }
		)
	);
	projectStore.id = 'p-test';
	projectStore.config = {
		...defaultProjectDraft(),
		name: 'Turin',
		region: { kind: 'bounds', bbox: [7.6, 45.0, 7.7, 45.1] }
	};
});

const mount = () =>
	render(Harness, {
		editor: AggregationPage,
		client: new QueryClient({ defaultOptions: { queries: { retry: false } } })
	});

const choice = (screen: Awaited<ReturnType<typeof mount>>, name: string) =>
	screen.getByRole('radio', { name, exact: true });

test('a project without areas shows results by grid and no upload', async () => {
	const screen = await mount();

	await expect.element(choice(screen, 'Grid')).toBeChecked();
	await expect.element(screen.getByText('The grid the figures are measured on')).toBeVisible();
	expect(document.querySelector('input[type="file"]')).toBeNull();
});

test('choosing custom areas without a file reveals the upload and stores nothing', async () => {
	const screen = await mount();

	await choice(screen, 'Custom areas').click();

	await expect.element(choice(screen, 'Custom areas')).toBeChecked();
	await expect.poll(() => document.querySelector('input[type="file"]')).not.toBeNull();
	expect(projectStore.config.custom_areas).toBeUndefined();
});

test('uploading after choosing custom areas reports by them', async () => {
	const screen = await mount();
	await choice(screen, 'Custom areas').click();
	await expect.poll(() => document.querySelector('input[type="file"]')).not.toBeNull();

	const input = document.querySelector('input[type="file"]') as HTMLInputElement;
	Object.defineProperty(input, 'files', {
		value: [new File(['{}'], 'districts.gpkg')],
		configurable: true
	});
	input.dispatchEvent(new Event('change', { bubbles: true }));

	await expect.poll(() => projectStore.config.custom_areas?.report_by_areas).toBe(true);
	expect(projectStore.config.custom_areas?.path).toBe(FILE.path);
});

test('choosing the grid keeps the file and stops reporting by it', async () => {
	projectStore.config.custom_areas = { ...FILE, report_by_areas: true };
	const screen = await mount();
	await expect.element(choice(screen, 'Custom areas')).toBeChecked();

	await choice(screen, 'Grid').click();

	expect(projectStore.config.custom_areas).toEqual({ ...FILE, report_by_areas: false });
	// The file is still there to remove or to choose again.
	await expect.element(screen.getByText('districts.gpkg')).toBeVisible();
});

test('choosing custom areas with a file already saved reports by it', async () => {
	projectStore.config.custom_areas = { ...FILE, report_by_areas: false };
	const screen = await mount();
	await expect.element(choice(screen, 'Grid')).toBeChecked();

	await choice(screen, 'Custom areas').click();

	expect(projectStore.config.custom_areas?.report_by_areas).toBe(true);
});

test('a draft saved before report_by_areas existed reads as Grid and still previews', async () => {
	// Old drafts hydrate as raw JSON: the key is absent, which means false.
	projectStore.config.custom_areas = { ...FILE };
	const screen = await mount();

	await expect.element(choice(screen, 'Grid')).toBeChecked();
	await expect
		.poll(() => post.mock.calls.some(([path]) => path === '/api/v1/custom-areas/preview'))
		.toBe(true);
});

test('with a file saved, the choice follows report_by_areas when it changes underneath', async () => {
	projectStore.config.custom_areas = { ...FILE, report_by_areas: true };
	const screen = await mount();
	await expect.element(choice(screen, 'Custom areas')).toBeChecked();

	// e.g. an undo, or a draft reloaded: not a click on the page
	projectStore.config.custom_areas = { ...FILE, report_by_areas: false };

	await expect.element(choice(screen, 'Grid')).toBeChecked();
});
