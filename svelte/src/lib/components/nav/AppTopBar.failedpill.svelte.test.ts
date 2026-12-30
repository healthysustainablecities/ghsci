// The pill loads lazily. When it cannot, no page says the run instead: the bar does.
import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';
import { page } from 'vitest/browser';

vi.mock('#lib/api/client.js', () => ({
	api: { GET: vi.fn(async () => ({ data: undefined, error: undefined })) }
}));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));
vi.mock('$app/state', () => ({
	page: { url: new URL('http://localhost/projects/p1') },
	navigating: { to: null }
}));
vi.mock('#lib/components/workflow/RunStatusControl.svelte', () => {
	throw new TypeError('Failed to fetch dynamically imported module');
});

import { projectStore } from '#lib/stores/project.svelte.js';
import AppTopBarHarness from './AppTopBarHarness.svelte';

test('a pill that cannot load says that the status could not be loaded', async () => {
	projectStore.id = 'p1';
	await render(AppTopBarHarness, { client: new QueryClient() });
	await expect.element(page.getByText("The run's status could not be loaded")).toBeVisible();
});
