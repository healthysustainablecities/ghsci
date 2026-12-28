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

import ClientHarness from './ClientHarness.svelte';
import SystemMaintenancePanel from './SystemMaintenancePanel.svelte';

beforeEach(() => {
	mocks.get.mockReset().mockResolvedValue({
		data: { categories: [], total_bytes: 0, warnings: [] },
		error: undefined
	});
	mocks.post.mockReset().mockResolvedValue({ data: undefined, error: undefined });
	mocks.del.mockReset().mockResolvedValue({ data: undefined, error: undefined });
});

test('factory reset is available without a current project', async () => {
	const screen = await render(ClientHarness, {
		component: SystemMaintenancePanel,
		client: new QueryClient({ defaultOptions: { queries: { retry: false } } })
	});

	await expect.element(screen.getByText('System maintenance')).toBeInTheDocument();
	await expect.element(screen.getByRole('button', { name: 'Delete everything' })).toBeEnabled();
	expect(mocks.get).toHaveBeenCalledWith('/api/v1/system/storage');
});

test('clearing downloads names the projects that may need a source update check', async () => {
	const names = ['Milan', 'Parma', 'Turin', 'Genoa', 'Pisa', 'Lucca', 'Siena'];
	mocks.get.mockImplementation(async (path: string) =>
		path === '/api/v1/system/cache/pinned-projects'
			? {
					data: names.map((name, i) => ({
						project_id: `p${i}`,
						name,
						datasets: ['OpenStreetMap extract']
					})),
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
	const screen = await render(ClientHarness, {
		component: SystemMaintenancePanel,
		client: new QueryClient({ defaultOptions: { queries: { retry: false } } })
	});

	await screen.getByRole('button', { name: 'Clear' }).first().click();

	await expect
		.element(
			screen.getByText(
				/ These projects may need Check for source updates before they can run again: Milan, Parma, Turin, Genoa, Pisa and 2 more\.$/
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
	const screen = await render(ClientHarness, {
		component: SystemMaintenancePanel,
		client: new QueryClient({ defaultOptions: { queries: { retry: false } } })
	});
	const clear = screen.getByRole('button', { name: 'Clear' }).first();
	await expect.element(clear).toBeEnabled();

	await clear.click();
	// Busy while the list loads: a second click asks nothing more, and the
	// button keeps the focus (a disabled one would drop it to the page top).
	await expect.element(clear).toHaveAttribute('aria-disabled', 'true');
	expect(clear.element().hasAttribute('disabled')).toBe(false);
	await expect.element(clear).toHaveFocus();
	(clear.element() as HTMLButtonElement).click();
	expect(
		mocks.get.mock.calls.filter(([path]) => path === '/api/v1/system/cache/pinned-projects')
	).toHaveLength(1);
	fail(new TypeError('Failed to fetch'));

	await expect.element(screen.getByText('Clear downloaded sources?')).toBeVisible();
	await expect
		.element(
			screen.getByText(/The projects that may need Check for source updates could not be listed\./)
		)
		.toBeVisible();
});

test('clearing downloads says nothing of projects when none may need it', async () => {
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
	const screen = await render(ClientHarness, {
		component: SystemMaintenancePanel,
		client: new QueryClient({ defaultOptions: { queries: { retry: false } } })
	});

	await screen.getByRole('button', { name: 'Clear' }).first().click();

	await expect.element(screen.getByText('Clear downloaded sources?')).toBeVisible();
	expect(screen.getByText(/need Check for source updates/).elements()).toHaveLength(0);
});
