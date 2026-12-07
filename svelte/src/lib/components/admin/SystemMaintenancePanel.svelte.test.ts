import { QueryClient } from '@tanstack/svelte-query';
import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
	get: vi.fn(),
	post: vi.fn(),
	del: vi.fn()
}));

vi.mock('$app/navigation', () => ({ goto: vi.fn() }));
vi.mock('#lib/admin/recentMfa.svelte.js', () => ({
	withRecentMfa: (request: () => Promise<unknown>) => request()
}));
vi.mock('#lib/stores/resetAll.js', () => ({ resetAllClientState: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({
	api: { GET: mocks.get, POST: mocks.post, DELETE: mocks.del }
}));

import SystemMaintenancePanelHarness from './SystemMaintenancePanelHarness.svelte';

beforeEach(() => {
	mocks.get.mockReset().mockResolvedValue({
		data: { categories: [], total_bytes: 0, warnings: [] },
		error: undefined
	});
	mocks.post.mockReset().mockResolvedValue({ data: undefined, error: undefined });
	mocks.del.mockReset().mockResolvedValue({ data: undefined, error: undefined });
});

test('factory reset is available without a current project', async () => {
	const screen = await render(SystemMaintenancePanelHarness, {
		client: new QueryClient({ defaultOptions: { queries: { retry: false } } })
	});

	await expect.element(screen.getByText('System maintenance')).toBeInTheDocument();
	await expect.element(screen.getByRole('button', { name: 'Delete everything' })).toBeEnabled();
	expect(mocks.get).toHaveBeenCalledWith('/api/v1/system/storage');
});

test('clearing downloads names the projects that will need a source update check', async () => {
	mocks.get.mockImplementation(async (path: string) =>
		path === '/api/v1/system/cache/pinned-projects'
			? {
					data: [
						{ project_id: 'p1', name: 'Milan', datasets: ['OpenStreetMap extract'] },
						{ project_id: 'p2', name: 'Parma', datasets: ['Transit timetable f-1'] }
					],
					error: undefined
				}
			: {
					data: {
						categories: [{ key: 'downloads', label: 'Downloads', bytes: 10 }],
						total_bytes: 10,
						warnings: []
					},
					error: undefined
				}
	);
	const screen = await render(SystemMaintenancePanelHarness, {
		client: new QueryClient({ defaultOptions: { queries: { retry: false } } })
	});

	await screen.getByRole('button', { name: 'Clear' }).first().click();

	await expect
		.element(
			screen.getByText(
				/ These projects will need Check for source updates before they can run again: Milan, Parma\.$/
			)
		)
		.toBeVisible();
});

test('clearing downloads opens without its list when the list cannot be loaded', async () => {
	let fail!: (reason: unknown) => void;
	mocks.get.mockImplementation(async (path: string) =>
		path === '/api/v1/system/cache/pinned-projects'
			? new Promise((_, reject) => (fail = reject))
			: {
					data: {
						categories: [{ key: 'downloads', label: 'Downloads', bytes: 10 }],
						total_bytes: 10,
						warnings: []
					},
					error: undefined
				}
	);
	const screen = await render(SystemMaintenancePanelHarness, {
		client: new QueryClient({ defaultOptions: { queries: { retry: false } } })
	});
	const clear = screen.getByRole('button', { name: 'Clear' }).first();
	await expect.element(clear).toBeEnabled();

	await clear.click();
	// Busy while the list loads: a second click asks nothing more.
	await expect.element(clear).toBeDisabled();
	fail(new TypeError('Failed to fetch'));

	await expect.element(screen.getByText('Clear downloaded sources?')).toBeVisible();
	await expect
		.element(
			screen.getByText(/The projects that will need Check for source updates could not be listed\./)
		)
		.toBeVisible();
});

test('clearing downloads says nothing of projects when none will need it', async () => {
	mocks.get.mockImplementation(async (path: string) =>
		path === '/api/v1/system/cache/pinned-projects'
			? { data: [], error: undefined }
			: {
					data: {
						categories: [{ key: 'downloads', label: 'Downloads', bytes: 10 }],
						total_bytes: 10,
						warnings: []
					},
					error: undefined
				}
	);
	const screen = await render(SystemMaintenancePanelHarness, {
		client: new QueryClient({ defaultOptions: { queries: { retry: false } } })
	});

	await screen.getByRole('button', { name: 'Clear' }).first().click();

	await expect.element(screen.getByText('Clear downloaded sources?')).toBeVisible();
	expect(screen.getByText(/will need Check for source updates/).elements()).toHaveLength(0);
});
