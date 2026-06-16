import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

// The bar calls projectsQuery() → api.GET('/api/v1/projects'); goto() for "All
// projects…"; and reads page.url.pathname for the active highlight.
const { get, goto } = vi.hoisted(() => ({ get: vi.fn(), goto: vi.fn() }));
vi.mock('$lib/api/client', () => ({ api: { GET: get } }));
vi.mock('$app/navigation', () => ({ goto }));
vi.mock('$app/state', () => ({ page: { url: { pathname: '/indicators' } } }));

import AppTopBarHarness from './AppTopBarHarness.svelte';
import { projectStore } from '$lib/stores/project.svelte';
import { topbar } from '$lib/stores/topbar.svelte';

beforeEach(() => {
	get.mockReset();
	goto.mockReset();
	get.mockResolvedValue({
		data: [
			{
				project_id: 'p1',
				codename: 'alpha',
				name: 'Alpha City',
				created_at: '2026-01-01T00:00:00Z'
			},
			{ project_id: 'p2', codename: 'beta', name: 'Beta City', created_at: '2026-01-02T00:00:00Z' }
		],
		error: undefined
	});
	projectStore.id = 'p1';
	projectStore.config = { ...projectStore.config, name: 'Alpha City', codename: 'alpha' };
	topbar.clear();
});

test('renders the brand + every section link', async () => {
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await expect.element(screen.getByRole('link', { name: 'GHSCI' })).toBeInTheDocument();
	for (const label of ['Explore', 'Results', 'Indicators', 'Data', 'Settings']) {
		await expect.element(screen.getByRole('link', { name: label })).toBeInTheDocument();
	}
});

test('highlights the active section via aria-current (mocked pathname /indicators)', async () => {
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await expect
		.element(screen.getByRole('link', { name: 'Indicators' }))
		.toHaveAttribute('aria-current', 'page');
	await expect
		.element(screen.getByRole('link', { name: 'Explore' }))
		.not.toHaveAttribute('aria-current');
});

test('the project switcher opens and lists the other projects', async () => {
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await screen.getByRole('button', { name: /alpha city/i }).click();
	await expect.element(screen.getByText('Beta City')).toBeInTheDocument();
});

test('"All projects…" routes to the project manager', async () => {
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await screen.getByRole('button', { name: /alpha city/i }).click();
	await screen.getByRole('menuitem', { name: /all projects/i }).click();
	expect(goto).toHaveBeenCalledWith('/?projects');
});

test('a registered page-action snippet renders in the bar', async () => {
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await expect.element(screen.getByRole('button', { name: /compute/i })).toBeInTheDocument();
});

test('no project open → only the brand (no section nav, no switcher)', async () => {
	projectStore.id = '';
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await expect.element(screen.getByRole('link', { name: 'GHSCI' })).toBeInTheDocument();
	expect(screen.getByRole('link', { name: 'Explore' }).query()).toBeNull();
});
