import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';
import { userEvent } from 'vitest/browser';

vi.mock('#lib/api/client.js', () => ({ api: { POST: vi.fn() } }));

import { recentMfa } from '#lib/admin/recentMfa.svelte.js';
import RecentMfaDialog from './RecentMfaDialog.svelte';

test('Escape cancels the action that was waiting, instead of leaving it pending', async () => {
	const screen = await render(RecentMfaDialog);
	const settled = vi.fn();
	void recentMfa.challenge().then(settled);
	await expect.element(screen.getByLabelText('Authentication code')).toBeVisible();

	await userEvent.keyboard('{Escape}');

	await vi.waitFor(() => expect(settled).toHaveBeenCalledWith(false));
	expect(recentMfa.open).toBe(false);
});
