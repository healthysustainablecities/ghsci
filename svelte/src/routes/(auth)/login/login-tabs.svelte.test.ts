import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';

vi.mock('$app/navigation', () => ({ goto: vi.fn() }));
vi.mock('$app/state', () => ({ page: { url: new URL('http://localhost/login') } }));
vi.mock('$app/paths', () => ({ match: async () => null }));
vi.mock('#lib/api/client.js', () => ({
	api: { GET: vi.fn().mockResolvedValue({ data: { providers: [] } }), POST: vi.fn() }
}));

import LoginPage from './+page.svelte';

test('which of the two forms is showing is exposed, not only drawn', async () => {
	const screen = await render(LoginPage);
	const signIn = screen.getByRole('radio', { name: 'Sign in' });
	const other = screen.getByRole('radio', { name: 'Request access' });
	await expect.element(signIn).toBeChecked();
	await expect.element(other).not.toBeChecked();
	await other.click();
	await expect.element(signIn).not.toBeChecked();
	await expect.element(other).toBeChecked();
});
