import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

const { get, pageState } = vi.hoisted(() => ({
	get: vi.fn(),
	pageState: { url: { pathname: '/projects/p1/settings/maintenance' } }
}));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));
vi.mock('$app/state', () => ({ page: pageState }));
vi.mock('#lib/api/client.js', () => ({
	// The store autosaves the draft `beforeEach` writes, one second later.
	api: { GET: get, PUT: vi.fn().mockResolvedValue({ error: undefined }), POST: vi.fn() }
}));

import Harness from '../SettingsPageTestHarness.svelte';
import MaintenancePage from './+page.svelte';
import { projectStore } from '#lib/stores/project.svelte.js';
import { defaultProjectDraft } from '#lib/stores/project/defaults.js';

beforeEach(() => {
	projectStore.id = 'p1';
	projectStore.config = { ...defaultProjectDraft(), name: 'Turin', codename: 'it_turin_2026' };
});

test('the integrity check can be tried again after the server could not be reached', async () => {
	const audit = '/api/v1/projects/{project_id}/curated-integrity';
	let reachable = false;
	get.mockImplementation((url: string) =>
		url !== audit
			? Promise.resolve({ data: undefined, error: undefined, response: { status: 200 } })
			: reachable
				? Promise.resolve({ data: undefined, error: { title: 'Busy' }, response: { status: 409 } })
				: Promise.reject(new TypeError('Failed to fetch'))
	);
	const screen = await render(Harness, { page: MaintenancePage, client: new QueryClient() });
	const check = screen.getByRole('button', { name: 'Check' });

	await check.click();
	await expect.element(screen.getByText('Could not audit curated integrity.')).toBeVisible();
	await expect.element(check).toBeEnabled();

	reachable = true;
	await check.click();
	await expect.element(screen.getByText('Busy')).toBeVisible();
});
