import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';

import SegmentedControl from './SegmentedControl.svelte';

const items = [
	{ value: 'switch', label: 'Switch project' },
	{ value: 'create', label: 'New project' }
];

test('renders a single-select segmented control and emits changes', async () => {
	const onValueChange = vi.fn();
	const screen = render(SegmentedControl, {
		value: 'switch',
		items,
		label: 'Project actions',
		onValueChange
	});

	await expect.element(screen.getByRole('group', { name: 'Project actions' })).toBeInTheDocument();
	await expect
		.element(screen.getByRole('radio', { name: 'Switch project' }))
		.toHaveAttribute('aria-checked', 'true');

	await screen.getByRole('radio', { name: 'New project' }).click();

	expect(onValueChange).toHaveBeenCalledWith('create');
	await expect
		.element(screen.getByRole('radio', { name: 'New project' }))
		.toHaveAttribute('aria-checked', 'true');
});
