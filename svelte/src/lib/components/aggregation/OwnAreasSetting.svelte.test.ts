// What the results are shown by, the user's own areas: the file, the areas on a map,
// the column that names them, and what the file holds. The preview is the server's;
// this suite routes its POST by path and checks what the setting asks and shows.
import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';
import type { Component } from 'svelte';

const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({
	api: { GET: get, POST: post, PUT: vi.fn().mockResolvedValue({ error: undefined }) }
}));
vi.mock('#lib/api/uploads.js', async (original) => ({
	...(await original<Record<string, unknown>>()),
	uploadFile: vi.fn().mockResolvedValue({
		path: '/uploads/u1/districts.gpkg',
		filename: 'districts.gpkg',
		size_bytes: 4
	})
}));
const { toast } = vi.hoisted(() => ({ toast: { success: vi.fn(), dismiss: vi.fn() } }));
vi.mock('svelte-sonner', () => ({ toast }));
vi.mock('#lib/components/widgets/MapPreview.svelte', async () => ({
	default: (await import('#lib/test/MapPreviewStub.svelte')).default
}));

import Harness from '#lib/test/EditorQueryHarness.svelte';
import OwnAreasSetting from './OwnAreasSetting.svelte';
import { projectStore } from '#lib/stores/project.svelte.js';
import { defaultProjectDraft } from '#lib/stores/project/defaults.js';

const PREVIEW_PATH = '/api/v1/custom-areas/preview';
const BOUNDS = {
	kind: 'bounds' as const,
	bbox: [7.6, 45.0, 7.7, 45.1] as [number, number, number, number]
};

function area(row: number, name: string, overlaps = false) {
	return {
		type: 'Feature',
		geometry: { type: 'Polygon', coordinates: [] },
		properties: { row, name, analysed_share: 1, overlaps }
	};
}

const PREVIEW = {
	areas: {
		type: 'FeatureCollection',
		features: [area(0, 'Centro', true), area(1, 'Crocetta', true), area(4, 'Lingotto')]
	},
	outside: { type: 'FeatureCollection', features: [] },
	columns: ['NOMBRE', 'CODIGO'],
	skipped: [
		{ row: 2, reason: 'no_polygon' },
		{ row: 3, reason: 'outside_region' },
		{ row: 5, reason: 'outside_region' }
	],
	skipped_counts: { no_polygon: 1, outside_region: 2 },
	file_overlaps: true,
	region: { type: 'Polygon', coordinates: [] },
	bbox: [7.6, 45.0, 7.7, 45.1]
};

let previewResult: unknown;

beforeEach(() => {
	localStorage.clear();
	get.mockReset();
	post.mockReset();
	get.mockResolvedValue({
		data: { region_boundary: { accept: '.geojson,.gpkg', max_size_bytes: 200_000_000 } },
		error: undefined
	});
	previewResult = { data: PREVIEW, error: undefined };
	post.mockImplementation((path: string) => {
		if (path === PREVIEW_PATH) return Promise.resolve(previewResult);
		// The region preview: geometry for the map.
		return Promise.resolve({
			data: { geometry_geojson: { type: 'Polygon', coordinates: [] }, bbox: BOUNDS.bbox },
			error: undefined
		});
	});
	projectStore.id = 'p-test';
	projectStore.config = { ...defaultProjectDraft(), name: 'Turin', region: { ...BOUNDS } };
});

// `props` is a render option too, so the harness's own props go under it.
const mount = () =>
	render(Harness, {
		props: {
			editor: OwnAreasSetting as Component,
			client: new QueryClient({ defaultOptions: { queries: { retry: false } } })
		}
	});

/** Press Undo in the last toast. */
const undo = () => toast.success.mock.lastCall![1].action.onClick();

function saveFile(extra: Record<string, unknown> = {}): void {
	projectStore.config.custom_areas = {
		path: '/uploads/u1/districts.gpkg',
		original_filename: 'districts.gpkg',
		name_column: null,
		report_by_areas: true,
		...extra
	};
}

function upload() {
	const input = document.querySelector('input[type="file"]') as HTMLInputElement;
	Object.defineProperty(input, 'files', {
		value: [new File(['{}'], 'districts.gpkg')],
		configurable: true
	});
	input.dispatchEvent(new Event('change', { bubbles: true }));
}

const previewCalls = () => post.mock.calls.filter(([path]) => path === PREVIEW_PATH);

test('own areas are chosen, then their file, which stays while the grid is chosen', async () => {
	const screen = await mount();
	await screen.getByRole('radio', { name: 'My own areas' }).click();
	expect(projectStore.config.custom_areas).toEqual({ report_by_areas: true });
	await expect.element(screen.getByText('Needed before the next run.')).toBeVisible();

	upload();
	await expect.element(screen.getByText('3 areas')).toBeVisible();
	const file = {
		path: '/uploads/u1/districts.gpkg',
		original_filename: 'districts.gpkg',
		size_bytes: 4
	};
	expect(projectStore.config.custom_areas).toEqual({ ...file, report_by_areas: true });

	await screen.getByRole('radio', { name: 'Grid cells' }).click();
	expect(projectStore.config.custom_areas).toEqual({ ...file, report_by_areas: false });
});

test('own areas without a file leave nothing behind when the grid is chosen', async () => {
	const screen = await mount();
	await screen.getByRole('radio', { name: 'My own areas' }).click();
	await screen.getByRole('radio', { name: 'Grid cells' }).click();
	expect(projectStore.config.custom_areas).toBeUndefined();
});

test('the preview is asked with the draft region, its CRSs and the file options', async () => {
	projectStore.config.metric_crs = { id: 'EPSG:32632' };
	saveFile({
		name_column: 'NOMBRE',
		layer: 'barrios',
		where: "tipo == 'b'",
		source_crs: 'EPSG:3003'
	});
	await mount();

	await expect.poll(() => previewCalls().length).toBe(1);
	expect(previewCalls()[0][1]).toEqual({
		body: {
			region: BOUNDS,
			default_source_crs: null,
			metric_crs: { id: 'EPSG:32632' },
			areas: {
				path: '/uploads/u1/districts.gpkg',
				original_filename: 'districts.gpkg',
				report_by_areas: true,
				name_column: 'NOMBRE',
				layer: 'barrios',
				where: "tipo == 'b'",
				source_crs: 'EPSG:3003'
			}
		}
	});
});

test('choosing Grid or Results by areas does not ask for the preview again', async () => {
	saveFile({ name_column: 'NOMBRE' });
	await mount();
	await expect.poll(() => previewCalls().length).toBe(1);

	projectStore.config.custom_areas!.report_by_areas = false;
	await new Promise((resolve) => setTimeout(resolve, 50));

	expect(previewCalls().length).toBe(1);
});

test('the outline is the region the preview clipped to, the region preview’s until it comes', async () => {
	const clipped = {
		type: 'Polygon',
		coordinates: [
			[
				[7.6, 45],
				[7.7, 45],
				[7.7, 45.1],
				[7.6, 45]
			]
		]
	};
	let arrive: (value: unknown) => void = () => {};
	previewResult = new Promise((resolve) => (arrive = resolve));
	saveFile();
	const screen = await mount();
	const outline = () => screen.getByTestId('map-stub').element().getAttribute('data-region');

	await expect.poll(outline).toBe(JSON.stringify({ type: 'Polygon', coordinates: [] }));
	arrive({ data: { ...PREVIEW, region: clipped }, error: undefined });
	await expect.poll(outline).toBe(JSON.stringify(clipped));
});

test('the name column lists the file’s columns, numbering first', async () => {
	saveFile();
	const screen = await mount();

	const select = screen.getByLabelText("Column with each area's name");
	await expect.element(select.getByRole('option', { name: 'CODIGO' })).toBeInTheDocument();
	const options = [...(select.element() as HTMLSelectElement).options].map((o) => o.text);
	expect(options).toEqual(['Number the areas', 'NOMBRE', 'CODIGO']);

	await select.selectOptions('NOMBRE');
	expect(projectStore.config.custom_areas?.name_column).toBe('NOMBRE');
	await select.selectOptions('Number the areas');
	expect(projectStore.config.custom_areas?.name_column).toBeNull();
});

test('the summary counts the areas, says which rows were skipped and why, and the overlap', async () => {
	saveFile();
	const screen = await mount();

	await expect.element(screen.getByText('3 areas')).toBeVisible();
	// The areas go to the map with the region.
	await expect.element(screen.getByTestId('map-stub')).toHaveAttribute('data-areas', '3');
	await expect.element(screen.getByText('Skipped, no polygon: row 3')).toBeVisible();
	await expect
		.element(screen.getByText('Skipped, outside the study region: rows 4, 6'))
		.toBeVisible();
	await expect.element(screen.getByText('Some areas overlap', { exact: false })).toBeVisible();
	// A short list mentions no limit on the map.
	await expect.element(screen.getByText(/The map shows the first/)).not.toBeInTheDocument();
});

test('a long list of skipped rows counts them all and names the rows listed', async () => {
	// The server lists the first twenty rows of a reason and counts them all.
	previewResult = {
		data: {
			...PREVIEW,
			skipped: Array.from({ length: 20 }, (_, row) => ({ row, reason: 'no_polygon' })),
			skipped_counts: { no_polygon: 25 }
		},
		error: undefined
	};
	saveFile();
	const screen = await mount();

	const rows = Array.from({ length: 20 }, (_, i) => i + 1).join(', ');
	await expect
		.element(screen.getByText(`Skipped, no polygon: 25 rows (${rows}, …)`, { exact: true }))
		.toBeVisible();
});

test('rows wholly outside the city beyond the listed ones say the map shows the first of them', async () => {
	previewResult = {
		data: {
			...PREVIEW,
			skipped: Array.from({ length: 20 }, (_, row) => ({ row, reason: 'outside_region' })),
			skipped_counts: { outside_region: 25 }
		},
		error: undefined
	};
	saveFile();
	const screen = await mount();

	await expect.element(screen.getByText(/The map shows the first 20\./)).toBeVisible();
});

test('a file without overlaps or skipped rows says only how many areas it holds', async () => {
	previewResult = {
		data: { ...PREVIEW, skipped: [], skipped_counts: {}, file_overlaps: false },
		error: undefined
	};
	saveFile();
	const screen = await mount();

	await expect.element(screen.getByText('3 areas')).toBeVisible();
	await expect.element(screen.getByText(/Skipped/)).not.toBeInTheDocument();
	await expect
		.element(screen.getByText('Some areas overlap', { exact: false }))
		.not.toBeInTheDocument();
});

test('a file the server refuses shows why', async () => {
	previewResult = {
		data: undefined,
		error: { status: 400, detail: 'The file has no layer named "barrios".' },
		response: { status: 400 }
	};
	saveFile();
	const screen = await mount();

	await expect.element(screen.getByText('The file has no layer named "barrios".')).toBeVisible();
});

test('without a region to clip to, nothing is asked and the page says to set one first', async () => {
	projectStore.config.region = { kind: 'place' };
	saveFile();
	const screen = await mount();

	await expect
		.element(screen.getByText('Set the study region first', { exact: false }))
		.toBeVisible();
	expect(previewCalls()).toHaveLength(0);
});

test('the advanced options are saved when a field is left', async () => {
	saveFile();
	const screen = await mount();

	await screen.getByText('More options').click();
	const layer = screen.getByLabelText('Layer');
	await layer.fill('barrios');
	(layer.element() as HTMLInputElement).dispatchEvent(new Event('change', { bubbles: true }));
	expect(projectStore.config.custom_areas?.layer).toBe('barrios');
	await layer.fill('');
	(layer.element() as HTMLInputElement).dispatchEvent(new Event('change', { bubbles: true }));
	expect(projectStore.config.custom_areas?.layer).toBeNull();
});

test('removing the file asks for another', async () => {
	saveFile();
	const screen = await mount();

	await expect.element(screen.getByText('districts.gpkg')).toBeVisible();
	await screen.getByRole('button', { name: 'Remove' }).click();

	expect(projectStore.config.custom_areas).toEqual({ report_by_areas: true });
	await expect.element(screen.getByText('districts.gpkg')).not.toBeInTheDocument();
});

test('removed areas come back as they were with Undo', async () => {
	saveFile({ name_column: 'NOMBRE' });
	const screen = await mount();
	await screen.getByRole('button', { name: 'Remove' }).click();
	await expect.element(screen.getByText('districts.gpkg')).not.toBeInTheDocument();

	undo();
	expect(projectStore.config.custom_areas).toEqual({
		path: '/uploads/u1/districts.gpkg',
		original_filename: 'districts.gpkg',
		name_column: 'NOMBRE',
		report_by_areas: true
	});
	await expect.element(screen.getByText('districts.gpkg')).toBeVisible();
});

test('Undo does nothing once another project is open', async () => {
	saveFile();
	const screen = await mount();
	await screen.getByRole('button', { name: 'Remove' }).click();
	projectStore.id = 'p-other';
	projectStore.config = { ...defaultProjectDraft(), name: 'Milan' };

	undo();
	expect(projectStore.config.custom_areas).toBeUndefined();
});
