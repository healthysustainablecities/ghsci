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
