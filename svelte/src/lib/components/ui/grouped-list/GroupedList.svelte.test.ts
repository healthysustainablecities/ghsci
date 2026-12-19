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

test('a detail sits after its row, outside the option, and does not choose it', async () => {
	const onSelect = vi.fn();
	await render(Harness, { onSelect });
	const detail = page.getByTestId('detail');
	expect(page.getByRole('option', { name: 'Bar' }).element().contains(detail.element())).toBe(
		false
	);
	await detail.click();
	expect(onSelect).not.toHaveBeenCalled();
});

test('a detail leaves with its row when search hides the row', async () => {
	await render(Harness, {});
	await expect.element(page.getByTestId('detail')).toBeInTheDocument();
	await page.getByPlaceholder('Search').fill('cafe');
	await expect.element(page.getByText('Cafe')).toBeVisible();
	await expect.element(page.getByTestId('detail')).not.toBeInTheDocument();
	await page.getByPlaceholder('Search').fill('');
	await expect.element(page.getByTestId('detail')).toBeInTheDocument();
});
