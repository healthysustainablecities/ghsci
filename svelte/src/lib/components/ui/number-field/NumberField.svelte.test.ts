import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';
import NumberField from './NumberField.svelte';

const field = async (props: Record<string, unknown>) => {
	const onchange = vi.fn();
	const onproblem = vi.fn();
	const screen = await render(NumberField, { value: 5, onchange, onproblem, ...props } as never);
	return { onchange, onproblem, input: screen.getByRole('spinbutton') };
};

test('a number within the limits is passed on', async () => {
	const { onchange, onproblem, input } = await field({ min: 1, max: 9 });
	await input.fill('7');
	expect(onchange).toHaveBeenLastCalledWith(7);
	expect(onproblem).toHaveBeenLastCalledWith(null);
});

test.each([
	[{ min: 1, max: 9 }, '12', 'Enter a number from 1 to 9.'],
	[{ min: 1, max: 9, integer: true }, '1.5', 'Enter a whole number from 1 to 9.'],
	[{ min: 0 }, '-1', 'Enter a number of at least 0.'],
	[{ above: 0 }, '0', 'Enter a number above 0.'],
	[{}, '', 'Enter a number.']
])('%o refuses "%s", says why and keeps what was typed', async (limits, typed, said) => {
	const { onchange, onproblem, input } = await field(limits);
	await input.fill(typed);
	expect(onchange).not.toHaveBeenCalled();
	expect(onproblem).toHaveBeenLastCalledWith(said);
	expect((input.element() as HTMLInputElement).value).toBe(typed);
});

test('empty is no value where that is an answer', async () => {
	const { onchange, onproblem, input } = await field({ optional: true, min: 1 });
	await input.fill('');
	expect(onchange).toHaveBeenLastCalledWith(null);
	expect(onproblem).toHaveBeenLastCalledWith(null);
});
