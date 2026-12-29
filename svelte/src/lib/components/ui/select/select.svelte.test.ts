import { render } from 'vitest-browser-svelte';
import { expect, test } from 'vitest';

import Select from './select.svelte';
import SelectField from './select-field.svelte';

const OPTIONS = [
	{ value: 'drop', label: 'Drop' },
	{ value: 'keep', label: 'Keep' }
];

test('options render as rows and onvalue reports the chosen one', async () => {
	let chosen = '';
	const screen = await render(Select, {
		'aria-label': 'Missing values',
		value: 'drop',
		options: OPTIONS,
		onvalue: (value: string) => (chosen = value)
	});
	const select = screen.getByRole('combobox', { name: 'Missing values' });
	await expect.element(select).toHaveDisplayValue('Drop');
	await select.selectOptions('Keep');
	expect(chosen).toBe('keep');
});

test('a disabled option is offered but not selectable', async () => {
	const screen = await render(Select, {
		'aria-label': 'Missing values',
		options: [OPTIONS[0], { value: 'keep', label: 'Keep', disabled: true }]
	});
	await expect.element(screen.getByRole('option', { name: 'Keep' })).toBeDisabled();
});

test('SelectField labels the select it generated an id for', async () => {
	const screen = await render(SelectField, { label: 'Missing values', options: OPTIONS });
	// Passes only if `for` and `id` match — the pair this component exists to keep.
	await expect.element(screen.getByLabelText('Missing values')).toHaveRole('combobox');
});

test('the hint of a SelectField is read with it', async () => {
	const screen = await render(SelectField, {
		label: 'Missing values',
		options: OPTIONS,
		hint: 'What to do with features lacking the value.'
	});
	await expect
		.element(screen.getByRole('combobox'))
		.toHaveAccessibleDescription('What to do with features lacking the value.');
});
