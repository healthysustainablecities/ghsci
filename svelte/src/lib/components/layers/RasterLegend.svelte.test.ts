import { QueryClient } from '@tanstack/svelte-query';
import { render } from 'vitest-browser-svelte';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import type { LayerManifestEntry } from '#lib/api/layers.js';
import Harness from '#lib/test/EditorQueryHarness.svelte';
import RasterLegend from './RasterLegend.svelte';

beforeEach(() => {
	vi.spyOn(globalThis, 'fetch').mockImplementation(async () =>
		Response.json({ percentiles: [0.1, 0.2, 0.3, 0.4, 0.5] })
	);
});
afterEach(() => vi.restoreAllMocks());

const legend = async (
	layer: Partial<LayerManifestEntry>,
	percentiles: number[] = [0.1, 0.2, 0.3, 0.4, 0.5]
) => {
	vi.spyOn(globalThis, 'fetch').mockImplementation(async () => Response.json({ percentiles }));
	const url = `/${layer.id}.json`;
	const screen = await render(Harness, {
		props: {
			client: new QueryClient(),
			editor: RasterLegend as never,
			props: { layer, url, label: 'x' }
		}
	});
	return screen.getByTestId(`raster-legend-${layer.id}`);
};

test('a composite band says its unit once, and that it is a hot-season composite', async () => {
	const shown = await legend({
		id: 'heat_ndvi',
		type_slug: 's2_hot_season',
		value_unit: 'ndvi',
		unit_label: 'NDVI (-1 to 1)'
	});
	await expect
		.element(shown.getByText('NDVI (-1 to 1) · hot-season composite, at its own resolution'))
		.toBeVisible();
	expect(shown.element().textContent?.split('NDVI')).toHaveLength(2);
});

test('a grid layer says its unit; a layer without one says nothing more', async () => {
	const grid = await legend({
		id: 'heat_child_dependency',
		type_slug: 'grid_cell',
		unit_label: 'children per 100'
	});
	await expect.element(grid.getByText('children per 100', { exact: true })).toBeVisible();
	// The caption is tied to the list, so a screen reader reads the unit with it.
	const list = grid.getByRole('list').element();
	expect(document.getElementById(list.getAttribute('aria-describedby') ?? '')?.textContent).toBe(
		'children per 100'
	);
	const ndvi = await legend({ id: 'ndvi_year', type_slug: 'ndvi_year', value_unit: 'ndvi' });
	await expect.element(ndvi.getByRole('list')).toBeVisible();
	expect(ndvi.element().querySelector('p')).toBeNull();
	expect(ndvi.getByRole('list').element().hasAttribute('aria-describedby')).toBe(false);
});

const classes = async (percentiles: number[]) => {
	const shown = await legend(
		{ id: 'heat_albedo', type_slug: 'landsat_hot_season', value_unit: 'index' },
		percentiles
	);
	await expect.element(shown.getByRole('list')).toBeVisible();
	return Array.from(shown.element().querySelectorAll('li span[aria-hidden]')).map(
		(el) => el.textContent ?? ''
	);
};

test('narrow classes get the decimals to read apart', async () => {
	const narrow = await classes([0.214, 0.218, 0.221, 0.226, 0.232]);
	const ends = narrow.flatMap((row) => row.split('–'));
	expect(new Set(ends.map((t) => t.length)).size).toBe(1);
	for (const [k, row] of narrow.entries()) {
		const [low, high] = row.split('–');
		expect(low).not.toBe(high);
		if (k > 0) expect(low).toBe(narrow[k - 1].split('–')[1]);
	}
	expect(ends[0].split('.')[1].length).toBeGreaterThan(2);
});

test('well-spread classes keep two decimals', async () => {
	const spread = await classes([0.1, 0.3, 0.5, 0.7, 0.9]);
	expect(spread.flatMap((row) => row.split('–')).every((t) => t.split('.')[1].length === 2)).toBe(
		true
	);
});

const pct = { id: 'heat_vulnerable_pct', type_slug: 'grid_cell', unit_label: '% of people' };

test('float noise around one value is one class, written once', async () => {
	const shown = await legend(pct, [30.44742774963379, 30.447429656982422]);
	await expect.element(shown.getByRole('list')).toBeVisible();
	expect(shown.element().querySelectorAll('li')).toHaveLength(1);
	expect(shown.element().querySelector('li span[aria-hidden]')?.textContent).toBe('30.4');
	expect(shown.element().querySelector('li .sr-only')?.textContent?.trim()).toBe('30.4');
});

test('a constant is one row, written once', async () => {
	const shown = await legend(
		{ ...pct, id: 'heat_hdi_deprivation', unit_label: 'deprivation (0 to 100)' },
		[9.85, 9.85, 9.85]
	);
	await expect.element(shown.getByRole('list')).toBeVisible();
	expect(shown.element().querySelectorAll('li')).toHaveLength(1);
	expect(shown.element().querySelector('li span[aria-hidden]')?.textContent).toBe('9.85');
});
