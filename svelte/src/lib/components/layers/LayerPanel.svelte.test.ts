import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test } from 'vitest';
import type { LayerManifestEntry } from '#lib/api/layers.js';
import LayerPanel from './LayerPanel.svelte';

type VisibleLayer = LayerManifestEntry & { visible: boolean };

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
		choropleth_stats: {
			attribute: 'population_total',
			min: 1,
			max: 10,
			percentiles: [1, 4, 7, 10]
		},
		geojson_url: '/grid',
		tile_url_template: null,
		baked_result_sets: {},
		visible: true,
		...partial
	};
}

beforeEach(() => {
	localStorage.clear();
});

// The row is [visibility] [legend symbol] [name] [count] [⋯]. Styling controls are
// NOT on the row — they live in the ⋯ popover, so a graduated layer and a flat one
// have the same shape and the count column never moves.
test('renders the grid_cell layer as Population without a row subtitle', async () => {
	// A `$state` array, as the analysis layers controller passes: the rows bind
	// `visible` straight into it.
	const layers = $state([layer({ name: 'Grid cells' })]);
	const screen = await render(LayerPanel, { layers });

	await expect
		.element(screen.getByRole('checkbox', { name: 'Show Population' }))
		.toBeInTheDocument();
	expect(screen.getByText('Grid cells').query()).toBeNull();
	expect(screen.getByText('Population per raster cell').query()).toBeNull();
	await expect.element(screen.getByText('12,345')).toBeInTheDocument();
	// No styling control sits inline beside the checkbox any more.
	expect(screen.getByLabelText('Color for Population').query()).toBeNull();
});

test('a graduated layer offers the palette, not a single colour', async () => {
	const layers = $state([layer({ name: 'Grid cells' })]);
	const screen = await render(LayerPanel, { layers });

	await screen.getByRole('button', { name: 'Style Population' }).click();
	await expect
		.element(screen.getByRole('radiogroup', { name: 'Choropleth palette' }))
		.toBeInTheDocument();
	// A graduated layer has no single colour to edit.
	expect(screen.getByLabelText('Color for Population').query()).toBeNull();
});

test('a flat layer exposes colour and size behind the styling menu', async () => {
	const layers = $state([
		layer({
			type_slug: 'open_space',
			name: 'Open spaces',
			count: 796,
			color: '#22c55e',
			choropleth_attribute: null,
			choropleth_stats: null
		})
	]);
	const screen = await render(LayerPanel, { layers });

	await expect.element(screen.getByText('Open spaces')).toBeInTheDocument();
	expect(screen.getByLabelText('Color for Open spaces').query()).toBeNull();

	await screen.getByRole('button', { name: 'Style Open spaces' }).click();
	await expect.element(screen.getByLabelText('Color for Open spaces')).toBeInTheDocument();
	// open_space renders as a fill, so its size is the BORDER width.
	await expect.element(screen.getByLabelText('Border width for Open spaces')).toBeInTheDocument();
});

const streets = () =>
	layer({
		type_slug: 'network',
		name: 'Street network',
		theme: 'streets',
		surface: false,
		transport: 'mvt',
		render_as: 'line',
		choropleth_attribute: null,
		choropleth_stats: null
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
		choropleth_stats: null,
		geojson_url: null,
		value_unit: 'ndvi',
		// no address: the legend asks the server for nothing in this test
		raster_url: null,
		visible: false,
		...more
	});

test('layers are grouped by what they are about, the boundary last and unnamed', async () => {
	const layers = $state([
		layer({ type_slug: 'region', name: 'Region', theme: 'reference', surface: false }),
		ndvi(),
		streets(),
		layer({})
	]);
	const screen = await render(LayerPanel, { layers });

	const headings = screen
		.getByRole('heading')
		.elements()
		.map((el) => el.textContent?.trim());
	expect(headings).toEqual(['Population', 'Streets', 'Green space']);
	const boxes = screen
		.getByRole('checkbox')
		.elements()
		.map((el) => el.getAttribute('aria-label'));
	expect(boxes).toEqual([
		'Show Population',
		'Show Street network',
		'Show NDVI, year',
		'Show Region'
	]);
	// a raster is one picture: no count of 1 beside it
	expect(
		screen.getByTestId('layer-row-ndvi_year').element().textContent?.replace(/\s+/g, ' ').trim()
	).toBe('NDVI, year');
});

test('the surface switched on last covers the other, and says so', async () => {
	const layers = $state([layer({}), ndvi(), streets()]);
	const screen = await render(LayerPanel, { layers });
	expect(screen.getByText(/Covered by/).query()).toBeNull();

	await screen.getByRole('checkbox', { name: 'Show NDVI, year' }).click();
	await expect
		.element(screen.getByTestId('layer-cover-grid_cell'))
		.toHaveTextContent('Covered by NDVI, year');
	// nothing switched off by itself
	await expect.element(screen.getByRole('checkbox', { name: 'Show Population' })).toBeChecked();
	expect(screen.getByTestId('layer-cover-ndvi_year').query()).toBeNull();
	expect(screen.getByTestId('layer-cover-network').query()).toBeNull();

	await screen.getByRole('checkbox', { name: 'Show NDVI, year' }).click();
	await expect.element(screen.getByTestId('layer-cover-grid_cell')).not.toBeInTheDocument();
});

test('a surface under a result on the map says the result covers it', async () => {
	const layers = $state([layer({}), streets()]);
	const screen = await render(LayerPanel, { layers, surfaceAbove: 'Walkability' });
	await expect
		.element(screen.getByTestId('layer-cover-grid_cell'))
		.toHaveTextContent('Covered by Walkability');
	expect(screen.getByTestId('layer-cover-network').query()).toBeNull();
});

test('a raster layer whose file is not written yet says it is not on the map yet', async () => {
	const layers = $state([layer({ transport: 'raster', raster_url: null })]);
	const screen = await render(LayerPanel, { layers });
	await expect
		.element(screen.getByTestId('layer-not-yet-grid_cell').getByText(/^Not on the map yet/))
		.toBeVisible();
});
