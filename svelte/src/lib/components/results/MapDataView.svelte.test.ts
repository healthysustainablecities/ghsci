import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';
import MapDataView from './MapDataView.svelte';
import type { ViewRow } from './viewRows';

const ROWS: ViewRow[] = [
	{ id: 'a', value: 20, population: 300, centre: [7.62, 45.03] },
	{ id: 'b', value: 40, population: 400, centre: [7.64, 45.03] },
	{ id: 'c', value: 10, population: 100, centre: [7.62, 45.04] }
];

test('reads the cells in view when it opens, and sorts them from their headers', async () => {
	const read = vi.fn(() => ({ rows: ROWS, areas: false }));
	const screen = await render(MapDataView, { read, unit: '' });
	expect(read).not.toHaveBeenCalled();

	await screen.getByRole('button', { name: 'Data table' }).click();
	const view = screen.getByRole('dialog', { name: 'Cells in view' });
	await expect.element(view).toBeVisible();
	expect(read).toHaveBeenCalledOnce();
	const table = view.getByRole('table', { name: 'Cells in view' });
	const rows = table.getByRole('row');
	// Highest value first.
	await expect
		.element(table.getByRole('columnheader', { name: 'Value' }))
		.toHaveAttribute('aria-sort', 'descending');
	await expect.element(rows.nth(1)).toMatchTextContent(/^40/);
	await expect.element(rows.nth(3)).toMatchTextContent(/^10/);

	const people = table.getByRole('columnheader', { name: 'People' });
	await table.getByRole('button', { name: 'People' }).click();
	await expect.element(people).toHaveAttribute('aria-sort', 'descending');
	await expect
		.element(table.getByRole('columnheader', { name: 'Value' }))
		.not.toHaveAttribute('aria-sort');
	const peopleOf = (row: number) => rows.nth(row).getByRole('cell').nth(1);
	await expect.element(peopleOf(1)).toHaveTextContent('400');
	await table.getByRole('button', { name: 'People' }).click();
	await expect.element(people).toHaveAttribute('aria-sort', 'ascending');
	await expect.element(peopleOf(1)).toHaveTextContent('100');
});

test('zoomed out it lists areas, says what their values are, and has no people column', async () => {
	const screen = await render(MapDataView, {
		read: () => ({ rows: ROWS.map((row) => ({ ...row, population: null })), areas: true }),
		unit: ''
	});
	await screen.getByRole('button', { name: 'Data table' }).click();
	const view = screen.getByRole('dialog', { name: 'Areas in view' });
	await expect.element(view.getByText(/average of the cells in it/)).toBeVisible();
	await expect.element(view.getByRole('columnheader', { name: 'People' })).not.toBeInTheDocument();
});

test('with nothing on screen it says how to get something', async () => {
	const screen = await render(MapDataView, { read: () => ({ rows: [], areas: false }), unit: '' });
	await screen.getByRole('button', { name: 'Data table' }).click();
	await expect.element(screen.getByText(/Nothing of this layer is on screen/)).toBeVisible();
});
