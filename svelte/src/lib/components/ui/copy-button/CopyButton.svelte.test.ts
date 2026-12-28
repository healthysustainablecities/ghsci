import { render } from 'vitest-browser-svelte';
import { createRawSnippet } from 'svelte';
import { expect, test, vi } from 'vitest';

const { error } = vi.hoisted(() => ({ error: vi.fn() }));
vi.mock('svelte-sonner', () => ({ toast: { error } }));

import CopyButton from './CopyButton.svelte';

const children = createRawSnippet(() => ({ render: () => '<span>Copy link</span>' }));

test('says "Copied" once it has copied, and why when the browser refuses', async () => {
	const write = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue();
	const screen = await render(CopyButton, { text: () => 'the link', children });

	await screen.getByRole('button', { name: 'Copy link' }).click();
	expect(write).toHaveBeenCalledWith('the link');
	await expect.element(screen.getByRole('status')).toHaveTextContent('Copied');

	write.mockRejectedValue(new Error('denied'));
	await screen.getByRole('button').click();
	await vi.waitFor(() => expect(error).toHaveBeenCalledOnce());
});
