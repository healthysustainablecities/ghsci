import { QueryClient } from '@tanstack/svelte-query';
import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

const { get, fetchClasses } = vi.hoisted(() => ({ get: vi.fn(), fetchClasses: vi.fn() }));

vi.mock('#lib/api/valuesTransport.js', () => ({
	fetchValueSummary: get,
	fetchValueClasses: fetchClasses
}));

import type { ComponentProps } from 'svelte';
import type MetricDistribution from './MetricDistribution.svelte';
import Harness from '#lib/test/MetricDistributionHarness.svelte';

const percentiles = (low: number, high: number) =>
	Float64Array.from({ length: 101 }, (_, i) => low + ((high - low) * i) / 100);
const summaryOf = (resultSetId: string, low: number, high: number) => ({
	resultSetId,
	indicatorSlug: 'm',
	grain: 'grid_cell',
	count: 101,
	finiteCount: 101,
	values: percentiles(low, high)
});
const itemOf = (id: string, distribution: object | null) => ({
	slug: id,
	name: id,
	result_grain: 'grid_cell',
	computation_kind: 'direct',
	value_type: 'numeric',
	unit: 'people_per_km2',
	result_set_id: id,
	network_mode: 'walking',
	distribution
});
const target = { value: 5700, share_slug: 'share' };
const density = {
	projectId: 'p1',
	item: itemOf('density', { city_slug: 'mean', target }),
	summary: summaryOf('density', 17, 18_400),
	scale: { breaks: [6000], colors: ['#440154', '#fde725'], min: 17, max: 18_400 },
	label: 'Density',
	unit: 'people per km²',
	city: { slug: 'share', result_set_id: 'share-id' }
};
const walkability = {
	...density,
	city: { slug: 'walk_mean', result_set_id: 'walk_mean-id' },
	item: itemOf('walk', { city_slug: 'walk_mean', target: null }),
	summary: summaryOf('walk', -7, 5),
	label: 'Walkability',
	unit: 'score'
};

const figures = (values: Record<string, number>) =>
	get.mockImplementation(async (_project: string, id: string) => {
		const slug = id.replace('-id', '');
		const value = values[slug];
		return {
			resultSetId: id,
			indicatorSlug: slug,
			grain: 'region',
			finiteCount: value === undefined ? 0 : 1,
			values: new Float64Array(value === undefined ? [] : [value])
		};
	});
const even = (_p: string, rsid: string, breaks: readonly number[]) =>
	Promise.resolve({
		resultSetId: rsid,
		breaks: [...breaks],
		cells: [...breaks.map(() => 1), 1],
		population: [...breaks.map(() => 10), 10] as number[] | null
	});
const widget = () => document.querySelector<HTMLElement>('[data-slot="metric-distribution"]');
type Widget = ComponentProps<typeof MetricDistribution>;
const show = (props: object) =>
	render(Harness, {
		client: new QueryClient({ defaultOptions: { queries: { retry: false } } }),
		widget: props as Widget
	});

beforeEach(() => {
	get.mockReset();
	fetchClasses.mockReset().mockImplementation(even);
	figures({ mean: 11_121, share: 88.4, walk_mean: 0.783 });
});

test('with a target: the stored share, and a sentence, chart and note on demand', async () => {
	const screen = await show(density);
	const readout = screen.getByRole('button', { name: '88.4 %' });
	await readout.click();
	await expect
		.element(screen.getByText(/88.4 % of residents live where this is at least 5,700 people per/))
		.toBeVisible();
	await expect.element(screen.getByText('Map squares with no value are left out.')).toBeVisible();
	await expect
		.element(screen.getByRole('table', { name: 'How residents are spread: Density' }))
		.toBeInTheDocument();
	expect(fetchClasses.mock.calls[0][2]).toContain(5700);
});

test('the share switched off: the average, and the target still marked', async () => {
	figures({ mean: 11_121 });
	const screen = await show({ ...density, city: { slug: 'mean', result_set_id: 'mean-id' } });
	await expect.element(screen.getByRole('button', { name: 'Average 11.1k' })).toBeVisible();
	expect(widget()!.querySelector('[data-target]')).not.toBeNull();
});

test('no target: the average, and no mark', async () => {
	const screen = await show(walkability);
	await expect.element(screen.getByRole('button', { name: 'Average 0.78' })).toBeVisible();
	expect(widget()!.querySelector('[data-target]')).toBeNull();
});

test.each([
	['no people', () => fetchClasses.mockResolvedValue({ breaks: [], cells: [1], population: null })],
	['the counts fail', () => fetchClasses.mockRejectedValue(new Error('no'))],
	['the city figures fail', () => get.mockRejectedValue(new Error('down'))],
	['no city figure', () => figures({})]
])('%s: nothing is shown', async (_name, arrange) => {
	arrange();
	await show(density);
	await expect.poll(() => fetchClasses.mock.calls.length + get.mock.calls.length).toBe(2);
	await expect.poll(widget).toBeNull();
});

test('one repeated value: nothing is shown, and nothing is counted', async () => {
	await show({ ...density, summary: summaryOf('density', 4, 4) });
	expect(widget()).toBeNull();
	expect(fetchClasses).not.toHaveBeenCalled();
});

test('a switch keeps the last metric whole until the next is in', async () => {
	const screen = await show(density);
	await expect.element(screen.getByRole('button', { name: '88.4 %' })).toBeVisible();
	let arrive = () => {};
	fetchClasses.mockImplementation(
		(p: string, r: string, breaks: readonly number[]) =>
			new Promise((resolve) => (arrive = () => resolve(even(p, r, breaks))))
	);
	await screen.rerender({ widget: walkability as Widget });
	await expect.poll(() => widget()!.querySelector('[aria-busy="true"]')).not.toBeNull();
	expect(widget()!.textContent).toContain('88.4 %');
	expect(widget()!.querySelector('svg')!.getAttribute('aria-label')).toContain('Density');
	expect(widget()!.querySelector('[data-target]')).not.toBeNull();

	arrive();
	await expect.element(screen.getByRole('button', { name: 'Average 0.78' })).toBeVisible();
	expect(widget()!.querySelector('svg')!.getAttribute('aria-label')).toContain('Walkability');
	expect(widget()!.querySelector('[data-target]')).toBeNull();
});

test('the city figures wait for a published version', async () => {
	const screen = await show({ ...density, city: null });
	await expect.poll(() => fetchClasses.mock.calls.length).toBe(1);
	expect(get).not.toHaveBeenCalled();
	await screen.rerender({ widget: density as Widget });
	await expect.element(screen.getByRole('button', { name: '88.4 %' })).toBeVisible();
});

test('a later read that fails leaves the chart it already has', async () => {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	const screen = await render(Harness, { client, widget: density as unknown as Widget });
	await expect.element(screen.getByRole('button', { name: '88.4 %' })).toBeVisible();
	fetchClasses.mockRejectedValue(new Error('down'));
	await client.invalidateQueries();
	await new Promise((done) => setTimeout(done, 50));
	expect(widget()).not.toBeNull();
});

test('a later grid cannot borrow an earlier average while its own city read is pending', async () => {
	const screen = await show(walkability);
	await expect.element(screen.getByRole('button', { name: 'Average 0.78' })).toBeVisible();
	get.mockImplementation(() => new Promise(() => {}));
	await screen.rerender({
		widget: {
			...walkability,
			summary: summaryOf('next', -7, 5),
			city: { slug: 'walk_mean', result_set_id: 'next-city' }
		} as Widget
	});
	await expect.poll(widget).toBeNull();
});

test.each([0, 2])(
	'a regional summary with %i finite values cannot supply an average',
	async (finiteCount) => {
		get.mockResolvedValue({
			resultSetId: 'walk_mean-id',
			indicatorSlug: 'walk_mean',
			grain: 'region',
			finiteCount,
			values: [1, 2]
		});
		await show(walkability);
		await expect.poll(() => get.mock.calls.length).toBe(1);
		expect(widget()).toBeNull();
	}
);
