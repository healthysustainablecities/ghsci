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
	// The chosen button differs from the other by background alone; a screen
	// reader hears two identical buttons.
	const screen = await render(LoginPage);
	const signIn = screen.getByRole('button', { name: 'Sign in', exact: true }).first();
	const other = screen.getByRole('button', { name: 'Request access' }).first();
	await expect.element(signIn).toHaveAttribute('aria-pressed', 'true');
	await expect.element(other).toHaveAttribute('aria-pressed', 'false');
	await other.click();
	await expect.element(signIn).toHaveAttribute('aria-pressed', 'false');
	await expect.element(other).toHaveAttribute('aria-pressed', 'true');
});
