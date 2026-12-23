import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

const { GET, POST, DELETE } = vi.hoisted(() => ({ GET: vi.fn(), POST: vi.fn(), DELETE: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({ api: { GET, POST, DELETE } }));

import Harness from './CitySnapshotsTestHarness.svelte';

const snapshot = {
	id: 's1',
	label: 'City in 2026',
	saved_at: '2026-12-22T10:00:00Z',
	results_at: '2026-12-20T10:00:00Z',
	size_bytes: 5 * 1024 * 1024
};
const ROUTE = '/api/v1/projects/{project_id}/city-snapshots';

beforeEach(() => {
	for (const call of [GET, POST, DELETE]) call.mockReset();
	GET.mockResolvedValue({ data: [], error: undefined });
});

const open = () => render(Harness, { client: new QueryClient() });

test('saves the results under the name given and lists the snapshot', async () => {
	const screen = await open();
	const save = screen.getByRole('button', { name: 'Save snapshot' });
	await expect.element(save).toBeDisabled();

	await screen.getByRole('textbox', { name: 'Name' }).fill('  City in 2026 ');
	POST.mockResolvedValue({ data: snapshot, error: undefined });
	GET.mockResolvedValue({ data: [snapshot], error: undefined });
	await save.click();

	await expect.element(screen.getByText('City in 2026', { exact: true })).toBeInTheDocument();
	await expect.element(screen.getByText(/Dec 20, 2026.*Dec 22, 2026.*5(\.0)? MB/)).toBeVisible();
	await expect.element(screen.getByRole('textbox', { name: 'Name' })).toHaveValue('');
	expect(POST).toHaveBeenCalledExactlyOnceWith(ROUTE, {
		params: { path: { project_id: 'p1' } },
		body: { label: 'City in 2026' }
	});
});

test('says why nothing was saved, and keeps the name', async () => {
	POST.mockResolvedValue({
		error: { status: 409, code: 'snapshot_inputs_missing', detail: 'the server no longer has X' },
		response: { status: 409 }
	});
	const screen = await open();
	await screen.getByRole('textbox', { name: 'Name' }).fill('2026');
	await screen.getByRole('button', { name: 'Save snapshot' }).click();
	await expect.element(screen.getByText(/the server no longer has X/)).toBeInTheDocument();
	await expect.element(screen.getByRole('textbox', { name: 'Name' })).toHaveValue('2026');
});

test('deletes a snapshot only once confirmed', async () => {
	GET.mockResolvedValue({ data: [snapshot], error: undefined });
	DELETE.mockResolvedValue({ error: undefined, response: { status: 204 } });
	const screen = await open();
	await screen.getByRole('button', { name: 'Delete “City in 2026”' }).click();
	expect(DELETE).not.toHaveBeenCalled();

	GET.mockResolvedValue({ data: [], error: undefined });
	await screen
		.getByRole('alertdialog')
		.getByRole('button', { name: /^Delete/ })
		.click();
	await vi.waitFor(() =>
		expect(DELETE).toHaveBeenCalledExactlyOnceWith(`${ROUTE}/{snapshot_id}`, {
			params: { path: { project_id: 'p1', snapshot_id: 's1' } }
		})
	);
	await expect.element(screen.getByText('City in 2026', { exact: true })).not.toBeInTheDocument();
});

test('shows what a snapshot was made from once its details are opened', async () => {
	const contents = {
		...snapshot,
		target_year: 2026,
		code_versions: ['abc1234/0.1.0'],
		inputs: [
			{
				role: 'raster_grid',
				title: 'GHS-POP',
				describes: '2025',
				projection: true,
				release: 'R2023A',
				retrieved_at: '2026-12-17T09:52:25Z',
				url: 'https://jrc.example/tile.zip',
				sha256: 'ab'.repeat(32),
				scene_ids: []
			},
			{
				role: 'landsat_hot_season',
				title: 'Landsat 8',
				describes: '2026-05-01/2026-08-31',
				projection: false,
				release: null,
				retrieved_at: '2026-12-18T09:52:25Z',
				url: null,
				sha256: null,
				scene_ids: ['LC08_A', 'LC08_B']
			}
		],
		files: [{ path: 'reports/en.pdf', sha256: 'cd'.repeat(32), size_bytes: 2048 }],
		not_kept: ['inputs/region/old.geojson']
	};
	GET.mockImplementation(async (path: string) => ({
		data: path === ROUTE ? [snapshot] : contents,
		error: undefined
	}));
	const screen = await open();
	const details = screen.getByText('What it was made from');
	await expect.element(details).toBeVisible();
	expect(GET).toHaveBeenCalledTimes(1); // the list alone

	await details.click();

	await expect
		.element(screen.getByText('2025 (projection) · R2023A · retrieved Dec 17, 2026'))
		.toBeVisible();
	await expect
		.element(screen.getByText('May 1, 2026 – Aug 31, 2026 · retrieved Dec 18, 2026'))
		.toBeVisible();
	await expect.element(screen.getByRole('link', { name: 'GHS-POP' })).toBeVisible();
	await expect.element(screen.getByText('Indicators for 2026 · GHSCI abc1234/0.1.0')).toBeVisible();
	await expect.element(screen.getByText('LC08_A')).not.toBeVisible();
	await screen.getByText('2 satellite scenes').click();
	await expect.element(screen.getByText('LC08_A')).toBeVisible();
	await screen.getByText('1 file kept').click();
	await expect.element(screen.getByText('cd'.repeat(32))).toBeVisible();
	await expect.element(screen.getByText('Not kept: inputs/region/old.geojson')).toBeVisible();
});

test('says so when what it was made from cannot be read', async () => {
	GET.mockImplementation(async (path: string) =>
		path === ROUTE
			? { data: [snapshot], error: undefined }
			: { error: { status: 500, detail: 'broken' }, response: { status: 500 } }
	);
	const screen = await open();
	await screen.getByText('What it was made from').click();
	await expect.element(screen.getByText('Could not load the details.')).toBeVisible();
});
