import type { ComponentProps } from 'svelte';
import { render } from 'vitest-browser-svelte';
import { expect, test } from 'vitest';
import Switch from './switch.svelte';

test('a switch takes its name from its label', async () => {
	const screen = await render(Switch, { 'aria-label': 'Scale symbols with zoom', checked: true });

	await expect
		.element(screen.getByRole('switch', { name: 'Scale symbols with zoom' }))
		.toBeChecked();
});

test('a switch without a name does not type-check', () => {
	// svelte-check is the assertion here: drop the name requirement from the
	// switch's props and this directive becomes an unused-directive error.
	// @ts-expect-error A switch shows no text of its own, so it needs a name.
	const props: ComponentProps<typeof Switch> = { checked: true };
	expect(props.checked).toBe(true);
});
