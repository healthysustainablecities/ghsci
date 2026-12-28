import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

// Upload profiles (so the dropzones configure themselves) and the upload itself.
const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({
	api: { GET: get, POST: post, PUT: vi.fn().mockResolvedValue({ error: undefined }) }
}));
const { toast } = vi.hoisted(() => ({ toast: { success: vi.fn(), dismiss: vi.fn() } }));
vi.mock('svelte-sonner', () => ({ toast }));

import Harness from '#lib/test/EditorQueryHarness.svelte';
import ReportSettingsPage from './+page.svelte';
import { projectStore } from '#lib/stores/project.svelte.js';
import { defaultProjectDraft } from '#lib/stores/project/defaults.js';

beforeEach(() => {
	localStorage.clear();
	get.mockReset();
	post.mockReset();
	get.mockImplementation((path: string) =>
		Promise.resolve({
			data: path.endsWith('/uploads/profiles')
				? {
						report_image: { accept: '.jpg,.jpeg,.png', max_size_bytes: 20_000_000 },
						region_boundary: { accept: '.geojson,.gpkg', max_size_bytes: 200_000_000 }
					}
				: undefined,
			error: undefined
		})
	);
	post.mockResolvedValue({
		data: { path: '/uploads/u1/cover.jpg', filename: 'cover.jpg', size_bytes: 4 },
		error: undefined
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

	await expect.element(screen.getByRole('switch')).toBeChecked();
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
	await screen.getByRole('switch').click();

	expect(reporting()!.templates).toEqual([]);
	await expect.element(screen.getByLabelText('DOI')).toBeDisabled();
});

test('publication: ready to publish, the DOI and one author per line', async () => {
	const screen = await mount();
	await screen.getByRole('checkbox', { name: 'Ready to publish' }).click();
	await screen.getByLabelText('DOI').fill('https://doi.org/10.1000/xyz');
	await screen.getByLabelText('Authors').fill('Jane Doe\n\n  John Roe ');

	expect(reporting()!.publication_ready).toBe(true);
	expect(reporting()!.doi).toBe('https://doi.org/10.1000/xyz');
	expect(projectStore.config.documentation!.authors).toEqual(['Jane Doe', 'John Roe']);
});

test('a photograph is uploaded, described, and removed', async () => {
	const screen = await mount();
	await expect.element(screen.getByLabelText('Credit').first()).toBeDisabled();

	const input = document.querySelectorAll('input[type="file"]')[0] as HTMLInputElement;
	const file = new File([new Uint8Array([0xff, 0xd8, 0xff, 0xe0])], 'cover.jpg', {
		type: 'image/jpeg'
	});
	Object.defineProperty(input, 'files', { value: [file], configurable: true });
	input.dispatchEvent(new Event('change', { bubbles: true }));

	await expect.poll(() => reporting()?.cover_image?.path).toBe('/uploads/u1/cover.jpg');
	expect(post).toHaveBeenCalledWith(
		'/api/v1/uploads',
		expect.objectContaining({ params: { query: { kind: 'report_image' } } })
	);
	await screen.getByLabelText('Description').first().fill('A tram on the seafront');
	await screen.getByLabelText('Credit').first().fill('Jane Doe, 2025');
	expect(reporting()!.cover_image).toEqual({
		path: '/uploads/u1/cover.jpg',
		credit: 'Jane Doe, 2025',
		description: 'A tram on the seafront'
	});

	await screen.getByRole('button', { name: 'Remove photograph' }).click();
	expect(reporting()!.cover_image).toBeNull();
	undo();
	expect(reporting()!.cover_image).toEqual({
		path: '/uploads/u1/cover.jpg',
		credit: 'Jane Doe, 2025',
		description: 'A tram on the seafront'
	});
	await expect.element(screen.getByText('cover.jpg')).toBeVisible();
});

test('a boundary layer gets a legend name from its file until one is written', async () => {
	post.mockResolvedValue({
		data: { path: '/uploads/u1/municipios.gpkg', filename: 'municipios.gpkg', size_bytes: 4 },
		error: undefined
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
			source: 'municipios',
			citation: '',
			where: null
		});
	await screen.getByLabelText('Name in the map legend').fill('IGN (2019)');
	expect(reporting()!.boundary_layers!.administrative!.source).toBe('IGN (2019)');
	await screen.getByRole('button', { name: 'Remove layer' }).click();
	expect(reporting()!.boundary_layers).toEqual({});
	undo();
	expect(reporting()!.boundary_layers!.administrative!.source).toBe('IGN (2019)');
});
