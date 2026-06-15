import { render } from 'vitest-browser-svelte';
import { expect, test } from 'vitest';
import BenchmarkCard from './BenchmarkCard.svelte';

test('summarises a value array (mean/median/min/max/count)', async () => {
	const screen = render(BenchmarkCard, {
		label: 'Population',
		caption: 'count per grid cell',
		values: [10, 20, 30, 40]
	});
	// label + caption render
	await expect.element(screen.getByText('Population')).toBeInTheDocument();
	await expect.element(screen.getByText('count per grid cell')).toBeInTheDocument();
	// mean = 25 (and the "mean" qualifier)
	await expect.element(screen.getByText('mean')).toBeInTheDocument();
	// min = 10, max = 40, cells = 4 (exact: '4' must not match '40', etc.)
	await expect.element(screen.getByText('10', { exact: true })).toBeInTheDocument();
	await expect.element(screen.getByText('40', { exact: true })).toBeInTheDocument();
	await expect.element(screen.getByText('4', { exact: true })).toBeInTheDocument();
});

test('ignores non-finite values (NaN / Infinity)', async () => {
	const screen = render(BenchmarkCard, {
		label: 'X',
		values: [Number.NaN, 5, Number.POSITIVE_INFINITY, 15]
	});
	// finite set is [5, 15] → 2 cells, min 5, max 15 (exact: '5' must not match '15')
	await expect.element(screen.getByText('5', { exact: true })).toBeInTheDocument();
	await expect.element(screen.getByText('15', { exact: true })).toBeInTheDocument();
	await expect.element(screen.getByText('2', { exact: true })).toBeInTheDocument();
});

test('shows a fallback when there are no values', async () => {
	const screen = render(BenchmarkCard, { label: 'Empty', values: [] });
	await expect.element(screen.getByText(/no values to summarise/i)).toBeInTheDocument();
});
