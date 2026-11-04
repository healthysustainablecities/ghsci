import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({
	api: { GET: get, POST: post, PUT: vi.fn().mockResolvedValue({ error: undefined }) }
}));

import Harness from '#lib/test/EditorQueryHarness.svelte';
import CustomAreasPage from './+page.svelte';
import { projectStore } from '#lib/stores/project.svelte.js';
import { defaultProjectDraft } from '#lib/stores/project/defaults.js';

beforeEach(() => {
	localStorage.clear();
	get.mockReset();
	post.mockReset();
	get.mockResolvedValue({
		data: { region_boundary: { accept: '.geojson,.gpkg', max_size_bytes: 200_000_000 } },
		error: undefined
	});
	post.mockResolvedValue({
		data: { path: '/uploads/u1/districts.gpkg', filename: 'districts.gpkg', size_bytes: 4 },
		error: undefined
	});
	projectStore.id = 'p-test';
	projectStore.config = { ...defaultProjectDraft(), name: 'Turin' };
});

const mount = () => render(Harness, { editor: CustomAreasPage, client: new QueryClient() });

test('a visit writes nothing and asks for no column before there is a file', async () => {
	const screen = await mount();

	await expect.element(screen.getByText('One file of polygons', { exact: false })).toBeVisible();
	await expect
		.element(screen.getByLabelText("Column with each area's name"))
		.not.toBeInTheDocument();
	expect(projectStore.config.custom_areas).toBeUndefined();
});

test('an uploaded file is saved with its name, and the column can be set', async () => {
	const screen = await mount();

	const input = document.querySelector('input[type="file"]') as HTMLInputElement;
	const file = new File(['{}'], 'districts.gpkg');
	Object.defineProperty(input, 'files', { value: [file], configurable: true });
	input.dispatchEvent(new Event('change', { bubbles: true }));

	await expect.element(screen.getByLabelText("Column with each area's name")).toBeVisible();
	expect(projectStore.config.custom_areas).toEqual({
		path: '/uploads/u1/districts.gpkg',
		original_filename: 'districts.gpkg',
		name_column: null
	});

	await screen.getByLabelText("Column with each area's name").fill('NOMBRE');
	expect(projectStore.config.custom_areas?.name_column).toBe('NOMBRE');
	await screen.getByLabelText("Column with each area's name").fill('');
	expect(projectStore.config.custom_areas?.name_column).toBeNull();
});

test('removing the file clears the section and offers the upload again', async () => {
	projectStore.config.custom_areas = {
		path: '/uploads/u1/districts.gpkg',
		original_filename: 'districts.gpkg',
		name_column: 'NOMBRE'
	};
	const screen = await mount();

	await expect.element(screen.getByText('districts.gpkg')).toBeVisible();
	await screen.getByRole('button', { name: 'Remove areas' }).click();

	expect(projectStore.config.custom_areas).toBeUndefined();
	await expect.element(screen.getByText('districts.gpkg')).not.toBeInTheDocument();
});
