import { render } from 'vitest-browser-svelte';
import { page, userEvent } from 'vitest/browser';
import { expect, test, vi } from 'vitest';

import Harness from './GroupedListHarness.svelte';

test('filters by search across groups', async () => {
	await render(Harness, {});
	await page.getByPlaceholder('Search').fill('caf');
	await expect.element(page.getByText('Cafe')).toBeVisible();
	await expect.element(page.getByText('Bar', { exact: true })).not.toBeInTheDocument();
	await expect.element(page.getByText('Dense')).not.toBeInTheDocument();
});

test('a chip shows one group', async () => {
	await render(Harness, {});
	const chip = page.getByRole('button', { name: 'Walkability' });
	await chip.click();
	await expect.element(chip).toHaveAttribute('aria-pressed', 'true');
	await expect.element(page.getByText('Dense')).toBeVisible();
	await expect.element(page.getByText('Bar', { exact: true })).not.toBeInTheDocument();
	await page.getByRole('button', { name: 'All' }).click();
	await expect.element(page.getByText('Bar', { exact: true })).toBeVisible();
});

test('Enter chooses the highlighted row', async () => {
	const onSelect = vi.fn();
	await render(Harness, { onSelect });
	await page.getByPlaceholder('Search').click();
	// The first row is highlighted on open; ArrowDown moves to the next.
	await userEvent.keyboard('{Enter}');
	expect(onSelect).toHaveBeenLastCalledWith({ id: 'bar', name: 'Bar' });
	await userEvent.keyboard('{ArrowDown}{Enter}');
	expect(onSelect).toHaveBeenLastCalledWith({ id: 'cafe', name: 'Cafe' });
});

test('slash focuses the search', async () => {
	await render(Harness, {});
	await userEvent.keyboard('/');
	await expect.element(page.getByPlaceholder('Search')).toHaveFocus();
});

test('the footer stays outside the scrolling list', async () => {
	await render(Harness, {});
	const list = page.getByRole('listbox').element();
	const foot = page.getByTestId('foot').element();
	expect(list.contains(foot)).toBe(false);
	expect(list.compareDocumentPosition(foot) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

test('checked rows are announced with aria-checked', async () => {
	await render(Harness, { ticked: true });
	await expect
		.element(page.getByRole('option', { name: 'Cafe' }))
		.toHaveAttribute('aria-checked', 'true');
	await expect
		.element(page.getByRole('option', { name: 'Bar' }))
		.toHaveAttribute('aria-checked', 'false');
});

test('without checked, rows carry no aria-checked', async () => {
	await render(Harness, {});
	await expect
		.element(page.getByRole('option', { name: 'Cafe' }))
		.not.toHaveAttribute('aria-checked');
});

// The plain list: rows that hold their own controls.
for (const as of ['listbox', 'list'] as const)
	test(`${as}: search and chips narrow the rows; an empty search says so`, async () => {
		await render(Harness, { as });
		await page.getByPlaceholder('Search').fill('caf');
		await expect.element(page.getByText('Cafe')).toBeVisible();
		await expect.element(page.getByText('Bar', { exact: true })).not.toBeInTheDocument();
		await page.getByPlaceholder('Search').fill('zzz');
		await expect.element(page.getByText(/Nothing matches/)).toBeVisible();
		await page.getByPlaceholder('Search').fill('');
		await page.getByRole('button', { name: 'Walkability' }).click();
		await expect.element(page.getByText('Dense')).toBeVisible();
		await expect.element(page.getByText('Cafe')).not.toBeInTheDocument();
	});

test('list: a searchbox, named sections and list items, no listbox', async () => {
	await render(Harness, { as: 'list' });
	await expect.element(page.getByRole('searchbox', { name: 'Indicators' })).toBeVisible();
	expect(page.getByRole('listbox').query()).toBeNull();
	expect(page.getByRole('combobox').query()).toBeNull();
	expect(page.getByRole('option').query()).toBeNull();
	const access = page.getByRole('region', { name: 'Access' });
	await expect.element(access.getByText('Access', { exact: true })).toBeVisible();
	expect(access.getByRole('listitem').all()).toHaveLength(2);
});

test('list: controls in a row are reached with Tab, and act on their own', async () => {
	const onSelect = vi.fn();
	await render(Harness, { as: 'list', onSelect, ticked: true });
	await page.getByRole('button', { name: 'Walkability' }).click();
	await userEvent.keyboard('{Tab}');
	await expect.element(page.getByRole('button', { name: 'Open Dense' })).toHaveFocus();
	await page.getByRole('button', { name: 'Open Dense' }).click();
	expect(onSelect).not.toHaveBeenCalled();
	expect(document.querySelector('[aria-checked]')).toBeNull();
});

test('list: slash focuses the search', async () => {
	await render(Harness, { as: 'list' });
	await userEvent.keyboard('/');
	await expect.element(page.getByRole('searchbox')).toHaveFocus();
});

test('chips are one height and the selected one takes the tint', async () => {
	await render(Harness, {});
	const chip = page.getByRole('button', { name: 'Walkability' });
	await chip.click();
	await expect.element(chip).toHaveClass('bg-accent');
	await expect.element(chip).not.toHaveClass('bg-primary');
	for (const name of ['All', 'Access', 'Walkability'])
		await expect.element(page.getByRole('button', { name })).toHaveClass('h-7');
});

test('the chip row is marked for its fade only while more lies to the right', async () => {
	await render(Harness, {});
	const row = page.getByRole('button', { name: 'All' }).element().parentElement!;
	let width = 300;
	Object.defineProperties(row, {
		clientWidth: { get: () => 100 },
		scrollWidth: { get: () => width },
		scrollLeft: { get: () => 0, configurable: true }
	});
	const scrolled = () => row.dispatchEvent(new Event('scroll'));
	scrolled();
	await expect.element(row).toHaveAttribute('data-more');
	Object.defineProperty(row, 'scrollLeft', { get: () => 200 });
	scrolled();
	await expect.element(row).not.toHaveAttribute('data-more');
	width = 400;
	scrolled();
	await expect.element(row).toHaveAttribute('data-more');
});
