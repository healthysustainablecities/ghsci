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

const legend = async (layer: Partial<LayerManifestEntry>) => {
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
