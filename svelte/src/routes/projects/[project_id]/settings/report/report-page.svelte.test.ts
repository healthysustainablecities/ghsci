import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

// Upload profiles (so the dropzones configure themselves) and the upload itself.
const { get, upload } = vi.hoisted(() => ({ get: vi.fn(), upload: vi.fn() }));
vi.mock('#lib/api/uploads.js', async (original) => ({
	...(await original<Record<string, unknown>>()),
	uploadFile: upload
}));
vi.mock('#lib/api/client.js', () => ({
	api: { GET: get, PUT: vi.fn().mockResolvedValue({ error: undefined }) }
}));
const { toast } = vi.hoisted(() => ({ toast: { success: vi.fn(), dismiss: vi.fn() } }));
vi.mock('svelte-sonner', () => ({ toast }));

import schema from '../../../../../../../tests/fixtures/project_config_schema_baseline.json';
import Harness from '#lib/test/EditorQueryHarness.svelte';
import ReportSettingsPage from './+page.svelte';
import { projectStore } from '#lib/stores/project.svelte.js';
import { defaultProjectDraft } from '#lib/stores/project/defaults.js';

beforeEach(() => {
	localStorage.clear();
	get.mockReset();
	upload.mockReset();
	get.mockImplementation((path: string) =>
		Promise.resolve({
			data: path.endsWith('/uploads/profiles')
				? {
						report_image: { accept: '.jpg,.jpeg,.png', max_size_bytes: 20_000_000 },
						region_boundary: { accept: '.geojson,.gpkg', max_size_bytes: 200_000_000 }
					}
				: path.endsWith('/config/schema')
					? schema
					: undefined,
			error: undefined
		})
	);
	upload.mockResolvedValue({
		path: '/uploads/u1/cover.jpg',
		filename: 'cover.jpg',
		size_bytes: 4
	});
	projectStore.id = 'p-test';
	projectStore.config = { ...defaultProjectDraft(), name: 'Turin', country: { code: 'IT' } };
});

const mount = () => render(Harness, { editor: ReportSettingsPage, client: new QueryClient() });
/** Press Undo in the last toast. */
const undo = () => toast.success.mock.lastCall![1].action.onClick();
const reporting = () => projectStore.config.reporting;

test('a visit writes nothing: no report settings means the defaults', async () => {
	const screen = await mount();

	await expect
		.element(screen.getByRole('switch', { name: 'Create after each update' }))
		.toBeChecked();
	// English, the default, cannot be the last language turned off
	await expect.element(screen.getByRole('checkbox', { name: 'English' })).toBeChecked();
	await expect.element(screen.getByRole('checkbox', { name: 'English' })).toBeDisabled();
	await expect.element(screen.getByLabelText('City name')).toHaveAttribute('placeholder', 'Turin');
	await expect.element(screen.getByLabelText('Country')).toHaveAttribute('placeholder', 'Italy');
	expect(reporting()).toBeUndefined();
});

test("each language has the city's own text, and an empty box falls back", async () => {
	const screen = await mount();
	await screen.getByRole('checkbox', { name: 'Spanish', exact: true }).click();
	expect(Object.keys(reporting()!.languages!)).toEqual(['en', 'es']);

	await screen.getByRole('button', { name: 'Spanish', exact: true }).click();
	await expect.element(screen.getByLabelText('Country')).toHaveAttribute('placeholder', 'Italia');
	await screen.getByLabelText('City context').fill('Una ciudad en la costa.');
	expect(reporting()!.languages!.es).toEqual({ city_context: 'Una ciudad en la costa.' });

	await screen.getByLabelText('City context').fill('');
	expect(reporting()!.languages!.es).toEqual({});
	expect(reporting()!.languages!.en).toEqual({});
});

test('turning the report off renders none and locks the rest', async () => {
	const screen = await mount();
	await screen.getByRole('switch', { name: 'Create after each update' }).click();

	expect(reporting()!.templates).toEqual([]);
	await expect.element(screen.getByLabelText('DOI')).toBeDisabled();
});

test('publication: ready to publish, the DOI and one author per line', async () => {
	const screen = await mount();
	await screen.getByRole('switch', { name: 'Final version' }).click();
	await screen.getByLabelText('DOI').fill('https://doi.org/10.1000/xyz');
	await screen.getByLabelText('Authors').fill('Jane Doe\n\n  John Roe ');

	expect(reporting()!.publication_ready).toBe(true);
	expect(reporting()!.doi).toBe('https://doi.org/10.1000/xyz');
	expect(projectStore.config.documentation!.authors).toEqual(['Jane Doe', 'John Roe']);
});

test('a photograph is uploaded, described, and removed', async () => {
	const screen = await mount();
	// What is said about a photograph comes with it.
	await expect.element(screen.getByText('Cover photograph')).toBeVisible();
	expect(screen.getByLabelText('Credit').query()).toBeNull();

	const input = document.querySelectorAll('input[type="file"]')[0] as HTMLInputElement;
	const file = new File([new Uint8Array([0xff, 0xd8, 0xff, 0xe0])], 'cover.jpg', {
		type: 'image/jpeg'
	});
	Object.defineProperty(input, 'files', { value: [file], configurable: true });
	input.dispatchEvent(new Event('change', { bubbles: true }));

	await expect.poll(() => reporting()?.cover_image?.path).toBe('/uploads/u1/cover.jpg');
	expect(upload.mock.lastCall![1]).toBe('report_image');
	await screen.getByLabelText('Description').fill('A tram on the seafront');
	await screen.getByLabelText('Credit').fill('Jane Doe, 2025');
	expect(reporting()!.cover_image).toEqual({
		path: '/uploads/u1/cover.jpg',
		original_filename: 'cover.jpg',
		size_bytes: 4,
		credit: 'Jane Doe, 2025',
		description: 'A tram on the seafront'
	});

	await screen.getByRole('button', { name: 'Remove' }).click();
	expect(reporting()!.cover_image).toBeNull();
	undo();
	expect(reporting()!.cover_image).toEqual({
		path: '/uploads/u1/cover.jpg',
		original_filename: 'cover.jpg',
		size_bytes: 4,
		credit: 'Jane Doe, 2025',
		description: 'A tram on the seafront'
	});
	await expect.element(screen.getByText('cover.jpg')).toBeVisible();
});

test('a boundary layer gets a legend name from its file until one is written', async () => {
	upload.mockResolvedValue({
		path: '/uploads/u1/municipios.gpkg',
		filename: 'municipios.gpkg',
		size_bytes: 4
	});
	const screen = await mount();
	// the administrative layer's dropzone follows the two photographs'
	const input = document.querySelectorAll('input[type="file"]')[2] as HTMLInputElement;
	const file = new File([new Uint8Array([1])], 'municipios.gpkg');
	Object.defineProperty(input, 'files', { value: [file], configurable: true });
	input.dispatchEvent(new Event('change', { bubbles: true }));

	await expect
		.poll(() => reporting()?.boundary_layers?.administrative)
		.toEqual({
			path: '/uploads/u1/municipios.gpkg',
			original_filename: 'municipios.gpkg',
			size_bytes: 4,
			source: 'municipios'
		});
	await screen.getByLabelText('Name in the map legend').fill('IGN (2019)');
	expect(reporting()!.boundary_layers!.administrative!.source).toBe('IGN (2019)');
	await screen.getByRole('button', { name: 'Remove' }).click();
	expect(reporting()!.boundary_layers).toEqual({});
	undo();
	expect(reporting()!.boundary_layers!.administrative!.source).toBe('IGN (2019)');
});

test('a language turned off comes back with its texts', async () => {
	projectStore.config.reporting = { languages: { en: {}, es: { name: 'Turín' } } };
	const screen = await mount();
	await screen.getByRole('checkbox', { name: 'Spanish', exact: true }).click();
	expect(Object.keys(reporting()!.languages!)).toEqual(['en']);
	undo();
	expect(reporting()!.languages!.es).toEqual({ name: 'Turín' });
});

test('a country or a language list that a project file got wrong does not break the page', async () => {
	projectStore.config.country = { code: 'Italy' };
	projectStore.config.reporting = { languages: {} };
	const screen = await mount();
	await expect.element(screen.getByLabelText('City name')).toBeVisible();
});

test('with the report off, a file dropped on it is not sent', async () => {
	projectStore.config.reporting = { templates: [] };
	const screen = await mount();
	const files = new DataTransfer();
	files.items.add(new File(['x'], 'cover.jpg'));
	const area = screen.getByRole('button', { name: 'Cover photograph' });
	await expect.element(area).toBeDisabled();
	area
		.element()
		.dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: files }));
	expect(upload).not.toHaveBeenCalled();
});
