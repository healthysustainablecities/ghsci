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
	const screen = render(CountryCodeCombobox, {
		value: '',
		countries,
		required: true,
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
	const screen = render(CountryCodeCombobox, {
		value: 'MA',
		countries
	});

	await expect.element(screen.getByText(/MA/)).toBeInTheDocument();
	await expect.element(screen.getByText(/Morocco/)).toBeInTheDocument();
});

test('ranks exact ISO code matches ahead of generic fuzzy matches', async () => {
	const screen = render(CountryCodeCombobox, {
		value: '',
		countries
	});

	await screen.getByLabelText('Country code').click();
	await screen.getByPlaceholder('Search country or code...').fill('IT');

	await expect.element(screen.getByText('Italy')).toBeInTheDocument();
	await expect.element(screen.getByText('Afghanistan')).not.toBeInTheDocument();
	await expect.element(screen.getByText('British Indian Ocean Territory')).not.toBeInTheDocument();
});
