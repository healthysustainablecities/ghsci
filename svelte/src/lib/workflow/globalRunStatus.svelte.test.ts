import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';
import { page } from 'vitest/browser';
import { QueryClient } from '@tanstack/svelte-query';

vi.mock('$app/navigation', () => ({ goto: vi.fn() }));
// The polls never answer: the reader is still loading.
vi.mock('#lib/api/client.js', () => ({
	api: { GET: vi.fn(() => new Promise(() => {})), POST: vi.fn(), PUT: vi.fn() }
}));

import EditorQueryHarness from '#lib/test/EditorQueryHarness.svelte';
import GlobalRunChipHarness from './GlobalRunChipHarness.svelte';

test('while the state loads the chip says nothing it does not know and offers no run', async () => {
	render(EditorQueryHarness, {
		client: new QueryClient(),
		editor: GlobalRunChipHarness
	});
	await expect.element(page.getByText('Loading', { exact: true })).toBeInTheDocument();
	await expect.element(page.getByText('Not run yet')).not.toBeInTheDocument();
	await expect.element(page.getByRole('button', { name: /Run analysis/ })).not.toBeInTheDocument();
});
