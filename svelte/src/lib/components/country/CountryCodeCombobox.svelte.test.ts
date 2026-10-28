import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';

import CountryCodeCombobox from './CountryCodeCombobox.svelte';

const countries = [
	{ code: 'AF', name: 'Afghanistan' },
	{ code: 'ES', name: 'Spain' },
	{ code: 'IO', name: 'British Indian Ocean Territory' },
	{ code: 'IT', name: 'Italy' },
	{ code: 'MA', name: 'Morocco' }
];

test('selects a country by name or ISO code', async () => {
	const onchange = vi.fn();
	const screen = await render(CountryCodeCombobox, {
		value: '',
		countries,
		onchange
	});

	await screen.getByLabelText('Country code').click();
	await screen.getByPlaceholder('Search country or code...').fill('ita');
	await screen.getByText('Italy').click();

	expect(onchange).toHaveBeenCalledWith('IT');
	await expect.element(screen.getByText(/IT/)).toBeInTheDocument();
	await expect.element(screen.getByText(/Italy/)).toBeInTheDocument();
});

test('shows the selected country when a value is provided', async () => {
	const screen = await render(CountryCodeCombobox, {
		value: 'MA',
		countries
	});

	await expect.element(screen.getByText(/MA/)).toBeInTheDocument();
	await expect.element(screen.getByText(/Morocco/)).toBeInTheDocument();
});

test('the button names the field and what it shows, word for word', async () => {
	// The name replaces the button's text. A name of just "Country code" left a
	// screen reader with no way to hear which country is set, and one that did not
	// contain the button's text left a voice-control user unable to say it.
	const screen = await render(CountryCodeCombobox, { value: 'MA', countries });
	await expect
		.element(screen.getByRole('button'))
		.toHaveAccessibleName('Country code: MA · Morocco');

	await screen.rerender({ value: 'XX' });
	await expect.element(screen.getByRole('button')).toHaveAccessibleName('Country code: XX');

	await screen.rerender({ value: '' });
	await expect
		.element(screen.getByRole('button'))
		.toHaveAccessibleName('Country code: Select country');
});

test('ranks exact ISO code matches ahead of generic fuzzy matches', async () => {
	const screen = await render(CountryCodeCombobox, {
		value: '',
		countries
	});

	await screen.getByLabelText('Country code').click();
	await screen.getByPlaceholder('Search country or code...').fill('IT');

	await expect.element(screen.getByText('Italy')).toBeInTheDocument();
	await expect.element(screen.getByText('Afghanistan')).not.toBeInTheDocument();
	await expect.element(screen.getByText('British Indian Ocean Territory')).not.toBeInTheDocument();
});

test('the search input points at a listbox that exists', async () => {
	// bits-ui derives `aria-controls` from the Viewport; with none mounted it emits
	// no such attribute at all, so the combobox names no popup. Asserting the id
	// RESOLVES covers both halves — missing attribute and dangling id.
	const screen = await render(CountryCodeCombobox, { value: '', countries });

	await screen.getByLabelText('Country code').click();
	const input = await screen.getByPlaceholder('Search country or code...').element();

	const controls = input.getAttribute('aria-controls');
	expect(controls).toBeTruthy();
	expect(document.getElementById(controls!)).not.toBeNull();
});

test('the no-match line sits outside the list of options', async () => {
	// A bare paragraph inside `role="listbox"` is announced as an option, so the
	// count a screen reader reads is one higher than the countries on offer.
	const screen = await render(CountryCodeCombobox, { value: '', countries });

	await screen.getByLabelText('Country code').click();
	const input = screen.getByPlaceholder('Search country or code...');

	// Absent while there ARE options. The old markup made message-and-results
	// together structurally impossible (mutually exclusive `{#if}` branches);
	// `Command.Empty` renders on bits-ui's own filtered count, so the state is
	// newly reachable and a permanently-mounted message would pass a
	// position-only assertion.
	await input.fill('it');
	await expect.element(screen.getByText('Italy')).toBeInTheDocument();
	await expect.element(screen.getByText('No country matches.')).not.toBeInTheDocument();

	await input.fill('zzzzz');

	const empty = await screen.getByText('No country matches.').element();
	expect(empty).toBeInTheDocument();
	expect(empty.closest('[role="listbox"]')).toBeNull();
});

test('the active option is announced while arrowing through the list', async () => {
	// bits-ui resolves aria-activedescendant by querying for the active item INSIDE
	// viewportNode, so without a Viewport it is not merely wrong — it never
	// resolves at all, and a screen reader reads nothing as the user arrows. This
	// is the half of the fix that the aria-controls test does not cover.
	const screen = await render(CountryCodeCombobox, { value: '', countries });

	await screen.getByLabelText('Country code').click();
	const input = screen.getByPlaceholder('Search country or code...');
	await input.fill('it');

	const el = await input.element();
	await expect
		.poll(() => {
			const active = el.getAttribute('aria-activedescendant');
			return active ? document.getElementById(active)?.getAttribute('role') : null;
		})
		.toBe('option');
});
