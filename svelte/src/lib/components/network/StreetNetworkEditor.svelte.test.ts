import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';

vi.mock('#lib/api/client.js', () => ({
	api: {
		GET: vi.fn().mockResolvedValue({ data: {}, error: undefined, response: { status: 200 } }),
		PUT: vi.fn().mockResolvedValue({ error: undefined }),
		POST: vi.fn().mockResolvedValue({ data: {}, error: undefined, response: { status: 200 } })
	}
}));

import StreetNetworkEditor from './StreetNetworkEditor.svelte';
import { projectStore } from '#lib/stores/project.svelte.js';

test('the map projection the graph is projected into is linked where it is set', async () => {
	projectStore.id = 'p-test';
	const screen = await render(StreetNetworkEditor);
	await expect
		.element(screen.getByRole('link', { name: 'Region' }))
		.toHaveAttribute('href', '/projects/p-test/settings/region');
});
