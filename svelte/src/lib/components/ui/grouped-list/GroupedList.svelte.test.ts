import { render } from 'vitest-browser-svelte';
import { page, userEvent } from 'vitest/browser';
import { expect, test } from 'vitest';

import Harness from './GroupedListHarness.svelte';

test('search and chips narrow the rows; an empty search says so', async () => {
	await render(Harness, {});
	await page.getByPlaceholder('Search').fill('caf');
	await expect.element(page.getByText('Cafe', { exact: true })).toBeVisible();
	await expect.element(page.getByText('Bar', { exact: true })).not.toBeInTheDocument();
	await expect.element(page.getByText('Dense', { exact: true })).not.toBeInTheDocument();
	await page.getByPlaceholder('Search').fill('zzz');
	await expect.element(page.getByText(/Nothing matches/)).toBeVisible();
	await page.getByPlaceholder('Search').fill('');
	const chip = page.getByRole('button', { name: 'Walkability' });
	await chip.click();
	await expect.element(chip).toHaveAttribute('aria-pressed', 'true');
	await expect.element(page.getByText('Dense', { exact: true })).toBeVisible();
	await expect.element(page.getByText('Cafe', { exact: true })).not.toBeInTheDocument();
	await page.getByRole('button', { name: 'All' }).click();
	await expect.element(page.getByText('Bar', { exact: true })).toBeVisible();
});

test('slash focuses the search', async () => {
	await render(Harness, {});
	await userEvent.keyboard('/');
	await expect.element(page.getByRole('searchbox', { name: 'Indicators' })).toHaveFocus();
});

test('the footer stays outside the scrolling list', async () => {
	await render(Harness, {});
	const scroller = page.getByRole('region', { name: 'Access' }).element().parentElement!;
	const foot = page.getByTestId('foot').element();
	expect(scroller.contains(foot)).toBe(false);
	expect(scroller.compareDocumentPosition(foot) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

test('a band names each run of rows, and goes with them', async () => {
	await render(Harness, {});
	const eating = page.getByRole('list', { name: 'Eating out' });
	expect(eating.getByRole('listitem').all()).toHaveLength(2);
	expect(page.getByRole('list', { name: 'Food shops' }).getByRole('listitem').all()).toHaveLength(
		1
	);
	await page.getByPlaceholder('Search').fill('market');
	await expect.element(page.getByText('Eating out')).not.toBeInTheDocument();
	await expect.element(page.getByText('Food shops')).toBeVisible();
	// A band is searched as well.
	await page.getByPlaceholder('Search').fill('eating');
	await expect.element(page.getByText('Cafe', { exact: true })).toBeVisible();
	await expect.element(page.getByText('Market', { exact: true })).not.toBeInTheDocument();
});

test('sections are named, and controls in a row are reached with Tab', async () => {
	await render(Harness, {});
	const access = page.getByRole('region', { name: 'Access' });
	expect(access.getByRole('listitem').all()).toHaveLength(3);
	await page.getByRole('button', { name: 'Walkability' }).click();
	await userEvent.keyboard('{Tab}');
	await expect.element(page.getByRole('button', { name: 'Open Dense' })).toHaveFocus();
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
