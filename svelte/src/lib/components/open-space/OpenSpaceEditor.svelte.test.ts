import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

// Keep autosave off the network.
vi.mock('$lib/api/client', () => ({
	api: {
		GET: vi.fn().mockResolvedValue({ data: {}, error: undefined, response: { status: 200 } }),
		PUT: vi.fn().mockResolvedValue({ error: undefined }),
		POST: vi.fn().mockResolvedValue({ error: undefined })
	}
}));

import OpenSpaceEditor from './OpenSpaceEditor.svelte';
import { projectStore } from '$lib/stores/project.svelte';

beforeEach(() => {
	localStorage.clear();
	projectStore.id = 'p-test';
	projectStore.config.open_space = undefined;
});

test('seeds open_space.threshold to the backend default (off) on mount', async () => {
	expect(projectStore.config.open_space).toBeUndefined();
	const screen = render(OpenSpaceEditor);

	await expect.element(screen.getByText('Minimum public area')).toBeInTheDocument();
	expect(projectStore.config.open_space?.threshold).toEqual({
		enabled: false,
		value: null,
		on_missing: 'keep'
	});
});

test('enabling the area filter seeds a value', async () => {
	const screen = render(OpenSpaceEditor);
	await screen.getByRole('switch').click();

	expect(projectStore.config.open_space?.threshold?.enabled).toBe(true);
	expect(projectStore.config.open_space?.threshold?.value).toBe(1);
});
