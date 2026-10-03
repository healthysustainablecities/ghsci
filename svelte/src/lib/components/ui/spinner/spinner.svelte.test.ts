import { render } from 'vitest-browser-svelte';
import { expect, test } from 'vitest';
import Spinner from './spinner.svelte';

test('the spinner draws in the current text colour', async () => {
	const screen = await render(Spinner);
	const icon = screen.getByRole('status', { name: 'Loading' });

	await expect.element(icon).toHaveAttribute('stroke', 'currentColor');
	expect(getComputedStyle(icon.element().querySelector('path') as Element).stroke).not.toBe('none');
});
