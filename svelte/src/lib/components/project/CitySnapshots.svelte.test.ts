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
