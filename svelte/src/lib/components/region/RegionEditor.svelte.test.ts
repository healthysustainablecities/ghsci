import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

const { post } = vi.hoisted(() => ({ post: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({
	api: { POST: post, PUT: vi.fn(), GET: vi.fn() }
}));

import Harness from '#lib/test/EditorQueryHarness.svelte';
import RegionEditor from './RegionEditor.svelte';

function candidates(...items: Record<string, unknown>[]) {
	return { data: { candidates: items, filtered_out: 0 }, error: undefined };
}

async function mount(props: Record<string, unknown>) {
	// The explicit `props:` form, because the harness has a prop OF THAT NAME —
	// testing-library treats a bare `props` key as the whole prop bag.
	return await render(Harness, {
		props: {
			client: new QueryClient({ defaultOptions: { queries: { retry: false } } }),
			editor: RegionEditor as never,
			props
		}
	});
}

beforeEach(() => {
	post.mockReset();
});

test('picking a candidate emits a pinned place region, carrying the buffer over', async () => {
	post.mockResolvedValue(
		candidates({
			display_name: 'Las Palmas de Gran Canaria, Canarias, España',
			osm_type: 'relation',
			osm_id: 6543210,
			country_code: 'ES',
			place_type: 'administrative',
			area_sqkm: 63
		})
	);
	const onregion = vi.fn();
	// A project that deliberately collects no buffer: the pick must not quietly
	// reset it to the 1600 m default.
	const screen = await mount({ region: { kind: 'bounds', buffer_m: 0 }, onregion });

	await screen.getByPlaceholder(/search for a city/i).fill('las palmas');
	await screen.getByText('Las Palmas de Gran Canaria').click();

	expect(onregion).toHaveBeenCalledTimes(1);
	expect(onregion.mock.calls[0][0]).toEqual({
		kind: 'place',
		query: 'Las Palmas de Gran Canaria, Canarias, España',
		country_code: 'ES',
		osm_type: 'relation',
		osm_id: 6543210,
		buffer_m: 0
	});
});

test('a candidate whose name does not contain the typed string still shows', async () => {
	// The geocoder ranks by its own rules — "turin" returns "Torino". bits-ui's
	// Command filters client-side unless told not to, which would hide exactly the
	// results a place search exists to surface.
	post.mockResolvedValue(
		candidates({
			display_name: 'Torino, Piemonte, Italia',
			osm_type: 'relation',
			osm_id: 1,
			place_type: 'administrative'
		})
	);
	const screen = await mount({ region: null, onregion: vi.fn() });

	await screen.getByPlaceholder(/search for a city/i).fill('turin');

	await expect.element(screen.getByText('Torino')).toBeInTheDocument();
});

test('searching does not start until the query is long enough', async () => {
	post.mockResolvedValue(candidates());
	const screen = await mount({ region: null, onregion: vi.fn() });

	await screen.getByPlaceholder(/search for a city/i).fill('la');

	await expect.element(screen.getByText(/three characters at least/i)).toBeInTheDocument();
	expect(post).not.toHaveBeenCalled();
});

test('coordinates are validated before anything is emitted', async () => {
	const onregion = vi.fn();
	const screen = await mount({ region: null, onregion });

	await screen.getByRole('button', { name: /coordinates/i }).click();
	// West/east reversed: the backend enforces the same rule, but a round trip to
	// be told so is a round trip wasted.
	await screen.getByLabelText('Min lon').fill('10');
	await screen.getByLabelText('Min lat').fill('45');
	await screen.getByLabelText('Max lon').fill('9');
	await screen.getByLabelText('Max lat').fill('46');
	await screen.getByRole('button', { name: /use this area/i }).click();

	await expect.element(screen.getByText(/west and south/i)).toBeInTheDocument();
	expect(onregion).not.toHaveBeenCalled();

	await screen.getByLabelText('Max lon').fill('11');
	await screen.getByRole('button', { name: /use this area/i }).click();

	expect(onregion).toHaveBeenCalledWith({
		kind: 'bounds',
		bbox: [10, 45, 11, 46],
		buffer_m: 1600
	});
});

test('pasted geometry is sniffed as GeoJSON or WKT', async () => {
	const onregion = vi.fn();
	const screen = await mount({ region: null, onregion });

	await screen.getByRole('button', { name: /paste wkt or geojson/i }).click();
	await screen
		.getByRole('textbox', { name: 'WKT or GeoJSON' })
		.fill('POLYGON((0 0, 0 1, 1 1, 0 0))');
	await screen.getByRole('button', { name: /use this area/i }).click();

	expect(onregion.mock.calls[0][0]).toMatchObject({
		kind: 'wkt',
		wkt: 'POLYGON((0 0, 0 1, 1 1, 0 0))',
		crs: 'EPSG:4326'
	});

	await screen
		.getByRole('textbox', { name: 'WKT or GeoJSON' })
		.fill('{ "type": "Point", "coordinates": [0, 0] }');
	await screen.getByRole('button', { name: /use this area/i }).click();

	expect(onregion.mock.calls[1][0]).toMatchObject({
		kind: 'geojson',
		geojson: { type: 'Point', coordinates: [0, 0] }
	});
});

test('geometry that starts like GeoJSON but does not parse is refused locally', async () => {
	const onregion = vi.fn();
	const screen = await mount({ region: null, onregion });

	await screen.getByRole('button', { name: /paste wkt or geojson/i }).click();
	await screen.getByRole('textbox', { name: 'WKT or GeoJSON' }).fill('{ not json');
	await screen.getByRole('button', { name: /use this area/i }).click();

	await expect.element(screen.getByText(/does not parse/i)).toBeInTheDocument();
	expect(onregion).not.toHaveBeenCalled();
});

test('a typed buffer is emitted when the field is left, before any delay', async () => {
	const onregion = vi.fn();
	const region = { kind: 'bounds', bbox: [10, 45, 11, 46], buffer_m: 1600 };
	const screen = await mount({ region, onregion });

	const field = screen.getByRole('spinbutton', { name: 'Acquisition buffer' });
	await field.fill('1200');
	(field.element() as HTMLInputElement).blur();

	// Synchronously: the click that took the focus away may leave the page (a
	// section link, Run analysis) well inside the slider's 150 ms settle delay.
	expect(onregion).toHaveBeenCalledWith({ ...region, buffer_m: 1200 });
});

test('a slider value still waiting is emitted when the editor goes away', async () => {
	const onregion = vi.fn();
	const region = { kind: 'bounds', bbox: [10, 45, 11, 46], buffer_m: 1600 };
	const screen = await mount({ region, onregion });

	const slider = screen.getByRole('slider', { name: 'Acquisition buffer' });
	(slider.element() as HTMLElement).focus();
	(slider.element() as HTMLElement).dispatchEvent(
		new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true })
	);
	expect(onregion).not.toHaveBeenCalled();
	await screen.unmount();

	expect(onregion).toHaveBeenCalledTimes(1);
	expect(onregion.mock.calls[0][0].buffer_m).toBeGreaterThan(1600);
});
