import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

// The real legend asks the server for its colours; here it only has to be mounted.
vi.mock('./RasterLegend.svelte', async () => ({
	default: (await import('#lib/test/MapLayerStub.svelte')).default
}));

import type { LayerManifestEntry } from '#lib/api/layers.js';
import GroupedLayers from './GroupedLayers.svelte';

type VisibleLayer = LayerManifestEntry & {
	visible: boolean;
	shownAt?: number;
	hiddenCategories?: string[];
};

function layer(partial: Partial<VisibleLayer>): VisibleLayer {
	return {
		type_slug: 'grid_cell',
		name: 'Population',
		role: 'input',
		theme: 'population',
		surface: true,
		transport: 'geojson',
		count: 12_345,
		render_as: 'fill',
		color: '#6366f1',
		z_index: 20,
		minzoom: 0,
		cluster: false,
		default_visible: false,
		scenario_aware: true,
		choropleth_attribute: 'population_total',
		geojson_url: '/grid',
		tile_url_template: null,
		visible: true,
		...partial
	};
}

beforeEach(() => {
	localStorage.clear();
});

const row = (screen: Awaited<ReturnType<typeof render>>, name: string | RegExp) =>
	screen.getByRole('option', { name });

// The row is [tick] [legend symbol] [name] [count] [⋯]. Styling lives in the ⋯
// popover, so a graduated layer and a flat one have the same shape.
test('renders the grid_cell layer as Population without a row subtitle', async () => {
	const layers = $state([layer({ name: 'Grid cells' })]);
	const screen = await render(GroupedLayers, { layers });

	await expect.element(row(screen, /Population/)).toBeInTheDocument();
	expect(screen.getByText('Grid cells').query()).toBeNull();
	expect(screen.getByText('Population per raster cell').query()).toBeNull();
	await expect.element(screen.getByText('12,345')).toBeInTheDocument();
	expect(screen.getByLabelText('Color for Population').query()).toBeNull();
});

test('a graduated layer offers the palette, not a single colour', async () => {
	const layers = $state([layer({ transport: 'raster', geojson_url: null })]);
	const screen = await render(GroupedLayers, { layers });

	await screen.getByRole('button', { name: 'Style Population' }).click();
	await expect
		.element(screen.getByRole('radiogroup', { name: 'Choropleth palette' }))
		.toBeInTheDocument();
	expect(screen.getByLabelText('Color for Population').query()).toBeNull();
});

test('a flat layer exposes colour and size behind the styling menu', async () => {
	const layers = $state([
		layer({
			type_slug: 'open_space',
			name: 'Open spaces',
			count: 796,
			color: '#22c55e',
			choropleth_attribute: null
		})
	]);
	const screen = await render(GroupedLayers, { layers });

	await expect.element(screen.getByText('Open spaces')).toBeInTheDocument();
	expect(screen.getByLabelText('Color for Open spaces').query()).toBeNull();

	await screen.getByRole('button', { name: 'Style Open spaces' }).click();
	await expect.element(screen.getByLabelText('Color for Open spaces')).toBeInTheDocument();
	await expect.element(screen.getByLabelText('Border width for Open spaces')).toBeInTheDocument();
	// opening the menu did not choose the row
	expect(layers[0].visible).toBe(true);
});

const streets = (more: Partial<VisibleLayer> = {}) =>
	layer({
		type_slug: 'network',
		name: 'Street network',
		theme: 'streets',
		surface: false,
		transport: 'mvt',
		render_as: 'line',
		choropleth_attribute: null,
		visible: false,
		...more
	});
const ndvi = (more: Partial<VisibleLayer> = {}) =>
	layer({
		type_slug: 'ndvi_year',
		name: 'NDVI, year',
		theme: 'green_space',
		transport: 'raster',
		render_as: 'raster',
		count: 1,
		z_index: 12,
		choropleth_attribute: null,
		geojson_url: null,
		value_unit: 'ndvi',
		raster_url: null,
		visible: false,
		...more
	});

test('choosing a row shows the layer and bumps shownAt; choosing again hides it', async () => {
	const layers = $state([streets()]);
	const screen = await render(GroupedLayers, { layers });

	await screen.getByText('Street network').click();
	expect(layers[0].visible).toBe(true);
	expect(layers[0].shownAt).toBeGreaterThan(0);
	await screen.getByText('Street network').click();
	expect(layers[0].visible).toBe(false);
});

test('layers are grouped by theme, the reference group last', async () => {
	const layers = $state([
		layer({ type_slug: 'region', name: 'Region', theme: 'reference', surface: false }),
		ndvi(),
		streets(),
		layer({})
	]);
	const screen = await render(GroupedLayers, { layers });

	const order = ['Population', 'Streets', 'Green space', 'Reference'].map(
		(h) => screen.getByText(h, { exact: true }).first().element() as HTMLElement
	);
	for (let i = 1; i < order.length; i++)
		expect(
			order[i - 1].compareDocumentPosition(order[i]) & Node.DOCUMENT_POSITION_FOLLOWING
		).toBeTruthy();
	// a raster is one picture: no count of 1 beside it
	expect(
		screen.getByTestId('layer-row-ndvi_year').element().textContent?.replace(/\s+/g, ' ').trim()
	).toBe('NDVI, year');
});

test('the surface switched on last covers the other, and says so', async () => {
	const layers = $state([layer({}), ndvi(), streets()]);
	const screen = await render(GroupedLayers, { layers });
	expect(screen.getByText(/Covered by/).query()).toBeNull();

	await screen.getByText('NDVI, year').click();
	await expect
		.element(screen.getByTestId('layer-cover-grid_cell'))
		.toHaveTextContent('Covered by NDVI, year');
	expect(layers[0].visible).toBe(true); // nothing switched off by itself
	expect(screen.getByTestId('layer-cover-ndvi_year').query()).toBeNull();
	expect(screen.getByTestId('layer-cover-network').query()).toBeNull();

	await screen.getByText('NDVI, year').first().click();
	await expect.element(screen.getByTestId('layer-cover-grid_cell')).not.toBeInTheDocument();
});

test('a surface under a result on the map says the result covers it', async () => {
	const layers = $state([layer({}), streets()]);
	const screen = await render(GroupedLayers, { layers, surfaceAbove: 'Walkability' });
	await expect
		.element(screen.getByTestId('layer-cover-grid_cell'))
		.toHaveTextContent('Covered by Walkability');
	expect(screen.getByTestId('layer-cover-network').query()).toBeNull();
});

test('a raster layer whose file is not written yet says it is not on the map yet', async () => {
	const layers = $state([layer({ transport: 'raster', raster_url: null })]);
	const screen = await render(GroupedLayers, { layers });
	await expect
		.element(screen.getByTestId('layer-not-yet-grid_cell').getByText(/^Not on the map yet/))
		.toBeVisible();
});

test('a visible POI layer lists its categories; unticking one hides it without choosing the row', async () => {
	const layers = $state([
		layer({
			type_slug: 'poi',
			name: 'Points of interest',
			theme: 'destinations',
			render_as: 'circle',
			choropleth_attribute: null,
			categories: [
				{ id: 'food', label: 'Food' },
				{ id: 'health', label: 'Health' }
			]
		} as Partial<VisibleLayer>)
	]);
	const screen = await render(GroupedLayers, { layers });
	await screen.getByRole('checkbox', { name: /Food/ }).click();
	expect(layers[0].hiddenCategories).toEqual(['food']);
	expect(layers[0].visible).toBe(true);
});

test('a visible raster layer with a file shows its legend', async () => {
	const layers = $state([ndvi({ visible: true, raster_url: '/r.tif' })]);
	const screen = await render(GroupedLayers, { layers });
	// the legend is mounted instead of the "not yet" note
	expect(screen.getByTestId('layer-not-yet-ndvi_year').query()).toBeNull();
	expect(screen.getByTestId('map-layer').query()).not.toBeNull();
});

test('a row announces whether its layer is shown', async () => {
	const layers = $state([streets(), ndvi({ visible: true })]);
	const screen = await render(GroupedLayers, { layers });
	await expect.element(row(screen, /Street network/)).toHaveAttribute('aria-checked', 'false');
	await expect.element(row(screen, /NDVI, year/)).toHaveAttribute('aria-checked', 'true');
	await screen.getByText('Street network').click();
	await expect.element(row(screen, /Street network/)).toHaveAttribute('aria-checked', 'true');
});

test('clicking the legend does not hide the layer, and it sits outside the option', async () => {
	const layers = $state([ndvi({ visible: true, raster_url: '/r.tif' })]);
	const screen = await render(GroupedLayers, { layers });
	const legend = screen.getByTestId('map-layer');
	expect(
		row(screen, /NDVI, year/)
			.element()
			.contains(legend.element())
	).toBe(false);
	(legend.element() as HTMLElement).click(); // the stub is empty, so a pointer click has no target
	expect(layers[0].visible).toBe(true);
});
