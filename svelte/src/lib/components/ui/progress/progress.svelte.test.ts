import { render } from 'vitest-browser-svelte';
import { expect, test } from 'vitest';
import Progress from './progress.svelte';

test('determinate: exposes a progressbar with the current value', async () => {
	const screen = await render(Progress, { value: 50 });
	const bar = screen.getByRole('progressbar');
	await expect.element(bar).toBeInTheDocument();
	await expect.element(bar).toHaveAttribute('aria-valuenow', '50');
});

test('indeterminate: omitting value yields the indeterminate state', async () => {
	const screen = await render(Progress, {});
	const bar = screen.getByRole('progressbar');
	await expect.element(bar).toHaveAttribute('data-state', 'indeterminate');
});
