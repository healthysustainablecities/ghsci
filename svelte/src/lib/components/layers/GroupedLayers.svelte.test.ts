import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

// The real legend asks the server for its colours; here it only has to be mounted.
vi.mock('./RasterLegend.svelte', async () => ({
	default: (await import('#lib/test/MapLayerStub.svelte')).default
}));

import type { LayerManifestEntry } from '#lib/api/layers.js';
import { scaleColours, scaleOfLayer } from '#lib/colours/index.js';
import GroupedLayers from './GroupedLayers.svelte';

type VisibleLayer = LayerManifestEntry & {
	visible: boolean;
	shownAt?: number;
	hiddenCategories?: string[];
};

function layer(partial: Partial<VisibleLayer>): VisibleLayer {
	return {
		id: 'population',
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

const show = (screen: Awaited<ReturnType<typeof render>>, name: string) =>
	screen.getByRole('checkbox', { name: `Show ${name}` });

// The row is [tick] [legend symbol] [name] [count] [⋯]. Styling lives in the ⋯
// popover, so a graduated layer and a flat one have the same shape.
test('renders the population layer without a row subtitle', async () => {
	const layers = $state([layer({ name: 'Grid cells' })]);
	const screen = await render(GroupedLayers, { layers });

	await expect.element(show(screen, 'Population')).toBeInTheDocument();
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
			id: 'open_space',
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
	// opening the menu did not tick the row
	expect(layers[0].visible).toBe(true);
});

const streets = (more: Partial<VisibleLayer> = {}) =>
	layer({
		id: 'network',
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
		id: 'ndvi_year',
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

test('ticking a layer shows it and bumps shownAt; clicking its name hides it again', async () => {
	const layers = $state([streets()]);
	const screen = await render(GroupedLayers, { layers });

	await show(screen, 'Street network').click();
	await expect.element(show(screen, 'Street network')).toBeChecked();
	expect(layers[0].visible).toBe(true);
	expect(layers[0].shownAt).toBeGreaterThan(0);
	await screen.getByText('Street network').click();
	expect(layers[0].visible).toBe(false);
});

test('the list holds real controls: no listbox, each layer a checkbox', async () => {
	const layers = $state([streets(), ndvi({ visible: true })]);
	const screen = await render(GroupedLayers, { layers });
	expect(screen.getByRole('listbox').query()).toBeNull();
	await expect.element(screen.getByRole('searchbox', { name: 'Map layers' })).toBeVisible();
	await expect.element(show(screen, 'Street network')).not.toBeChecked();
	await expect.element(show(screen, 'NDVI, year')).toBeChecked();
});

test('layers are grouped by theme, the reference group last', async () => {
	const layers = $state([
		layer({
			id: 'region',
			type_slug: 'region',
			name: 'Region',
			theme: 'reference',
			surface: false
		}),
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

test('only the surface that shows opens its legend, with no note on the covered one', async () => {
	const layers = $state([
		layer({ transport: 'raster', raster_url: '/p.tif' }),
		ndvi({ raster_url: '/r.tif' })
	]);
	const screen = await render(GroupedLayers, { layers });
	await screen.getByText('NDVI, year').click();
	const row = (id: string) => screen.getByTestId(`layer-row-${id}`);
	await expect.element(row('ndvi_year').getByTestId('map-layer')).toBeInTheDocument();
	expect(row('population').getByTestId('map-layer').query()).toBeNull();
	expect(row('population').element().textContent?.trim()).toBe('Population');
	expect(layers[0].visible).toBe(true); // nothing switched off by itself
});

test('a surface under a result on the map opens no legend', async () => {
	const layers = $state([ndvi({ visible: true, raster_url: '/r.tif' })]);
	const screen = await render(GroupedLayers, { layers, resultAbove: true });
	expect(screen.getByTestId('map-layer').query()).toBeNull();
});

test('a raster layer whose file is not written yet says it is not on the map yet', async () => {
	const layers = $state([layer({ transport: 'raster', raster_url: null })]);
	const screen = await render(GroupedLayers, { layers });
	await expect
		.element(screen.getByTestId('layer-not-yet-population').getByText(/^Not on the map yet/))
		.toBeVisible();
});

test('a visible POI layer lists its categories; unticking one hides it, the layer stays', async () => {
	const layers = $state([
		layer({
			id: 'poi',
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

test('clicking the legend does not hide the layer', async () => {
	const layers = $state([ndvi({ visible: true, raster_url: '/r.tif' })]);
	const screen = await render(GroupedLayers, { layers });
	const legend = screen.getByTestId('map-layer');
	(legend.element() as HTMLElement).click(); // the stub is empty, so a pointer click has no target
	expect(layers[0].visible).toBe(true);
});

test('two bands of one composite are two rows, named by the manifest', async () => {
	const band = (id: string, name: string, z_index: number) =>
		layer({
			id,
			type_slug: 'landsat_hot_season',
			name,
			theme: 'urban_heat',
			transport: 'raster',
			z_index,
			choropleth_attribute: null,
			raster_url: `/${id}.json`,
			visible: false
		});
	const layers = $state([
		band('heat_lst', 'Land surface temperature', 0),
		band('heat_albedo', 'Surface reflectivity', 1)
	]);
	const screen = await render(GroupedLayers, { layers });
	await show(screen, 'Surface reflectivity').click();
	await show(screen, 'Land surface temperature').click();
	const row = (id: string) => screen.getByTestId(`layer-row-${id}`);
	await expect.element(row('heat_lst').getByTestId('map-layer')).toBeInTheDocument();
	expect(row('heat_albedo').getByTestId('map-layer').query()).toBeNull();
});

test("a raster layer's symbol shows the scale its map is drawn on", async () => {
	const layers = $state([
		layer({ transport: 'raster' }),
		layer({ id: 'heat_lst', name: 'Temperature', theme: 'urban_heat', transport: 'raster' })
	]);
	const screen = await render(GroupedLayers, { layers });
	for (const id of ['population', 'heat_lst']) {
		const row = screen.getByTestId(`layer-row-${id}`);
		await expect.element(row).toBeInTheDocument();
		const shades = [...row.element().querySelectorAll<HTMLElement>('span[style^="background"]')];
		const wanted = scaleColours(scaleOfLayer(id), 5).map((colour) => {
			const probe = document.createElement('span');
			probe.style.background = colour;
			return probe.style.background;
		});
		expect(shades.map((el) => el.style.background)).toEqual(wanted);
	}
});
