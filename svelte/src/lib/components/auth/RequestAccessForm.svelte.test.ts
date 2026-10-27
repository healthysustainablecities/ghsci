import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';

vi.mock('#lib/api/client.js', () => ({ api: { POST: vi.fn() } }));

import RequestAccessForm from './RequestAccessForm.svelte';

test('the form says what the address is for, where it asks for it', async () => {
	// Article 13: the people filling this in have no account, so this link is
	// the only way they reach the notice before they hand over an address.
	const screen = await render(RequestAccessForm);

	await expect.element(screen.getByText(/used only to answer this request/)).toBeVisible();
	await expect
		.element(screen.getByRole('link', { name: 'privacy notice' }))
		.toHaveAttribute('href', '/privacy');
});
