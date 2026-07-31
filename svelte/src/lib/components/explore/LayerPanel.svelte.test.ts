import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test } from 'vitest';
import type { LayerManifestEntry } from '$lib/api/layers';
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
		visible: true,
		...partial
	};
}

beforeEach(() => {
	localStorage.clear();
});

test('renders the grid_cell layer as Population without a row subtitle', async () => {
	const screen = render(LayerPanel, { layers: [layer({ name: 'Grid cells' })] });

	await expect
		.element(screen.getByRole('checkbox', { name: 'Show Population' }))
		.toBeInTheDocument();
	await expect
		.element(screen.getByRole('button', { name: 'Change Population palette' }))
		.toBeInTheDocument();
	expect(screen.getByText('Grid cells').query()).toBeNull();
	expect(screen.getByText('Population per raster cell').query()).toBeNull();
	await expect.element(screen.getByText('12,345')).toBeInTheDocument();
	expect(screen.getByLabelText('Color for Population').query()).toBeNull();
});

test('keeps color override controls for flat layers', async () => {
	const screen = render(LayerPanel, {
		layers: [
			layer({
				type_slug: 'open_space',
				name: 'Open spaces',
				count: 796,
				color: '#22c55e',
				choropleth_attribute: null,
				choropleth_stats: null
			})
		]
	});

	await expect.element(screen.getByText('Open spaces')).toBeInTheDocument();
	await expect.element(screen.getByLabelText('Color for Open spaces')).toBeInTheDocument();
});
