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

const open = () =>
	render(Harness, {
		client: new QueryClient({ defaultOptions: { queries: { retry: false } } })
	});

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

test('offers a snapshot as a file, and says what it leaves out', async () => {
	GET.mockResolvedValue({ data: [snapshot], error: undefined });
	const screen = await open();
	const link = screen.getByRole('link', { name: 'Download “City in 2026”' });
	await expect
		.element(link)
		.toHaveAttribute('href', '/api/v1/projects/p1/city-snapshots/s1/export');
	await expect.element(link).toHaveAttribute('download');
	await expect.element(screen.getByText(/without an open licence/)).toBeVisible();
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
		not_kept: ['inputs/region/old.geojson'],
		rerun: null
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

const indicator = (slug: string, verdict: string, max_difference: number | null = 0) => ({
	slug,
	network_mode: null,
	verdict,
	values: 100,
	changed: verdict === 'identical' ? 0 : 7,
	max_difference
});
const ended = {
	status: 'succeeded',
	started_at: '2036-12-23T10:00:00Z',
	finished_at: '2036-12-23T10:09:00Z',
	error: null,
	code_versions: ['fff1234/9.0.0'],
	libraries: [{ name: 'geos', before: '3.14.1', now: '4.0.0' }],
	indicators: [
		indicator('green_index', 'identical'),
		indicator('pop_density', 'within_tolerance', 1e-9),
		indicator('walkability', 'different', 0.25),
		indicator('park_access', 'different', null),
		indicator('old_score', 'missing', null)
	]
};
const running = { ...ended, status: 'running', finished_at: null, indicators: [], libraries: [] };

/** Open the card of one snapshot whose re-run is what `rerun()` says when asked. */
async function opened(rerun: () => unknown) {
	GET.mockImplementation(async (path: string) => ({
		data:
			path === ROUTE
				? [snapshot]
				: {
						...snapshot,
						target_year: 2026,
						code_versions: ['abc1234/0.1.0'],
						inputs: [],
						files: [],
						not_kept: [],
						rerun: rerun()
					},
		error: undefined
	}));
	const screen = await open();
	await screen.getByText('What it was made from').click();
	return screen;
}
const RERUN = {
	params: { path: { project_id: 'p1', snapshot_id: 's1' } }
};

test('runs a snapshot again and says how each indicator compares', async () => {
	let now: unknown = null;
	const screen = await opened(() => now);
	POST.mockImplementation(async () => {
		now = running;
		return { data: undefined, error: undefined, response: { status: 202 } };
	});
	await screen.getByRole('button', { name: 'Run again' }).click();
	expect(POST).toHaveBeenCalledExactlyOnceWith(`${ROUTE}/{snapshot_id}/rerun`, RERUN);
	await expect.element(screen.getByText(/^Running again since/)).toBeVisible();
	await expect.element(screen.getByRole('button', { name: 'Run again' })).not.toBeInTheDocument();

	now = ended; // found by asking again, with nobody touching the page

	await expect
		.element(
			screen.getByText(
				'Run again on Dec 23, 2036 with GHSCI fff1234/9.0.0: 1 of 5 indicators identical, 1 within rounding.'
			),
			{ timeout: 8000 }
		)
		.toBeVisible();
	await expect
		.element(screen.getByText('walkability · 7 of 100 values, by at most 0.25'))
		.toBeVisible();
	await expect.element(screen.getByText('park_access · 7 of 100 values')).toBeVisible();
	await expect.element(screen.getByText('No longer computed: old_score')).toBeVisible();
	await expect
		.element(screen.getByText('Library versions that changed: geos 3.14.1 → 4.0.0'))
		.toBeVisible();
	await expect.element(screen.getByRole('button', { name: 'Run again' })).toBeVisible();
});

test('stops a re-run', async () => {
	let now: unknown = running;
	const screen = await opened(() => now);
	DELETE.mockImplementation(async () => {
		now = null;
		return { error: undefined, response: { status: 204 } };
	});
	await screen.getByRole('button', { name: 'Stop' }).click();
	expect(DELETE).toHaveBeenCalledExactlyOnceWith(`${ROUTE}/{snapshot_id}/rerun`, RERUN);
	await expect.element(screen.getByRole('button', { name: 'Run again' })).toBeVisible();
});

test('says why a re-run did not start, or failed', async () => {
	const screen = await opened(() => ({
		...running,
		status: 'failed',
		error: 'no such loader',
		code_versions: []
	}));
	await expect.element(screen.getByText('The last re-run failed.')).toBeVisible();
	await expect.element(screen.getByText('no such loader')).toBeVisible();
	POST.mockResolvedValue({
		error: { status: 409, code: 'snapshot_unusable', detail: 'a file is damaged' },
		response: { status: 409 }
	});
	await screen.getByRole('button', { name: 'Run again' }).click();
	await expect.element(screen.getByText(/a file is damaged/)).toBeVisible();
});

test('says it is loading, then that nothing is saved yet', async () => {
	let answer: (value: unknown) => void = () => {};
	GET.mockReturnValue(new Promise((resolve) => (answer = resolve)));
	const screen = await open();
	await expect.element(screen.getByText('Loading snapshots…')).toBeInTheDocument();
	expect(screen.getByText('No snapshots saved yet.').elements()).toHaveLength(0);
	answer({ data: [], error: undefined });
	await expect.element(screen.getByText('No snapshots saved yet.')).toBeVisible();
});

test('a list or details that failed to load can be asked for again', async () => {
	const failed = { error: { status: 500 }, response: { status: 500 } };
	GET.mockResolvedValue(failed);
	const screen = await open();
	await expect.element(screen.getByText('Could not load the snapshots.')).toBeVisible();

	GET.mockImplementation(async (path: string) => (path === ROUTE ? { data: [snapshot] } : failed));
	await screen.getByRole('button', { name: 'Try again' }).click();
	await screen.getByText('What it was made from').click();
	await expect.element(screen.getByText('Could not load the details.')).toBeVisible();
	await expect.element(screen.getByRole('button', { name: 'Try again' })).toBeVisible();
});
