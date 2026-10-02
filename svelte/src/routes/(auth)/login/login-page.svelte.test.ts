import { userEvent } from 'vitest/browser';
import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';

const { goto } = vi.hoisted(() => ({ goto: vi.fn() }));
vi.mock('$app/navigation', () => ({ goto }));
vi.mock('$app/state', () => ({
	page: { url: new URL('http://localhost/login?next=/no-such-page') }
}));
// SvelteKit's own route table, reduced to the one route this test needs to miss.
vi.mock('$app/paths', () => ({
	match: async (url: string) => (url === '/' ? { id: '/', params: {} } : null)
}));
vi.mock('#lib/api/client.js', () => ({
	api: {
		GET: vi.fn().mockResolvedValue({ data: { providers: [] } }),
		POST: vi.fn().mockResolvedValue({ data: { email: 'a@b.c', mfa_required: false } })
	}
}));

import LoginPage from './+page.svelte';

test('signing in with a `next` that matches no route lands on the projects list', async () => {
	// SvelteKit 3's `goto` rejects such an address, which left the visitor
	// signed in but stuck on this form.
	const screen = await render(LoginPage);

	await screen.getByLabelText('Email').fill('a@b.c');
	await screen.getByLabelText('Password').fill('correct horse');
	await userEvent.keyboard('{Enter}');

	await expect.poll(() => goto.mock.calls).toEqual([['/']]);
});
