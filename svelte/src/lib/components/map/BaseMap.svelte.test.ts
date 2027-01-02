// The "Map display" menu on a REAL MapLibre map (empty style: nothing leaves the
// machine). Imports app.css because the map's height comes from Tailwind.
import '../../../app.css';
import { page } from 'vitest/browser';
import { render } from 'vitest-browser-svelte';
import { AJAXError, type GeoJSONSource, type Map as MlMap } from 'maplibre-gl';
import { afterEach, expect, test, vi } from 'vitest';
import * as m from '#lib/paraglide/messages.js';
import { getLocale, overwriteGetLocale } from '#lib/paraglide/runtime.js';
import { expectConsoleOutput } from '#lib/test/consoleGuard.js';

vi.mock('#lib/components/map/basemap.js', async (importOriginal) => {
	const actual = await importOriginal<typeof import('#lib/components/map/basemap.js')>();
	const empty = { version: 8, sources: {}, layers: [] };
	return {
		...actual,
		defaultBasemapStyleFor: (theme: 'light' | 'dark') => ({
			...actual.defaultBasemapStyleFor(theme),
			url: empty as unknown as string
		})
	};
});

import BaseMap from './BaseMap.svelte';
import BaseMapHarness from './BaseMapHarness.svelte';

let target: HTMLDivElement | undefined;
afterEach(() => {
	target?.remove();
	localStorage.removeItem('ghsci_map_view');
});

async function mount(props: { viewControl?: boolean }) {
	target = document.createElement('div');
	target.style.cssText = 'width: 400px; height: 320px';
	document.body.append(target);
	let map: MlMap | undefined;
	const screen = await render(BaseMapHarness, {
		target,
		props: { ...props, onmap: (m) => (map = m) }
	});
	return { screen, getMap: () => vi.waitUntil(() => map, { timeout: 10_000 }) };
}

test('the menu offers the three views and the basemap', async () => {
	await mount({});
	await page.getByRole('button', { name: 'Map display' }).click();
	await expect.element(page.getByRole('menuitemradio', { name: '2D' })).toBeVisible();
	await expect.element(page.getByRole('menuitemradio', { name: 'Tilted' })).toBeVisible();
	await expect.element(page.getByRole('menuitemradio', { name: '3D buildings' })).toBeVisible();
	await expect.element(page.getByRole('menuitemradio', { name: 'Dark' })).toBeVisible();
	// Each radio group is named, for a screen reader entering it.
	await expect
		.element(page.getByRole('group', { name: 'View', exact: true }).first())
		.toBeVisible();
	await expect
		.element(page.getByRole('group', { name: 'Basemap', exact: true }).first())
		.toBeVisible();
});

test('a map opens on its 3D buildings', async () => {
	const { getMap } = await mount({});
	const map = await getMap();
	await vi.waitUntil(() => Math.round(map.getPitch()) === 60, { timeout: 10_000 });
	await page.getByRole('button', { name: 'Map display' }).click();
	await expect
		.element(page.getByRole('menuitemradio', { name: '3D buildings' }))
		.toHaveAttribute('aria-checked', 'true');
});

test('a view chosen on this device is the one the next map opens in', async () => {
	const first = await mount({});
	await first.getMap();
	await page.getByRole('button', { name: 'Map display' }).click();
	await page.getByRole('menuitemradio', { name: '2D' }).click();
	expect(localStorage.getItem('ghsci_map_view')).toBe('"flat"');
	target?.remove();

	const map = await (await mount({})).getMap();
	expect(map.getPitch()).toBe(0);
});

test('choosing Tilted tilts the map', async () => {
	const { getMap } = await mount({});
	const map = await getMap();
	await page.getByRole('button', { name: 'Map display' }).click();
	await page.getByRole('menuitemradio', { name: 'Tilted' }).click();
	await vi.waitUntil(() => Math.round(map.getPitch()) === 50, { timeout: 10_000 });
	expect(map.getPitch()).toBeGreaterThan(45);
});

test('without the view control there is no View group, and the map eases back to 2D', async () => {
	const { screen, getMap } = await mount({});
	const map = await getMap();
	await page.getByRole('button', { name: 'Map display' }).click();
	await page.getByRole('menuitemradio', { name: 'Tilted' }).click();
	await vi.waitUntil(() => Math.round(map.getPitch()) === 50, { timeout: 10_000 });

	await screen.rerender({ viewControl: false });
	await vi.waitUntil(() => map.getPitch() === 0, { timeout: 10_000 });
	await page.getByRole('button', { name: 'Map display' }).click();
	await expect.element(page.getByRole('menuitemradio', { name: 'Dark' })).toBeVisible();
	await expect.element(page.getByRole('menuitemradio', { name: 'Tilted' })).not.toBeInTheDocument();
});

/** What the server answers for a layer it cannot serve, as MapLibre reports it. */
function refuse(map: MlMap, sourceId: string, code: string) {
	const url = `${window.location.origin}/api/v1/projects/p/tiles/${sourceId}/0/0/0.mvt`;
	const error = new AJAXError(409, 'Conflict', url, new Blob([JSON.stringify({ code })]));
	map.fire('error', { error, sourceId });
}

const addSource = (map: MlMap, id: string) =>
	map.addSource(id, { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });

test('layers whose data is gone say so, for as long as one of them is on the map', async () => {
	expectConsoleOutput(/A map request failed/);
	const { getMap } = await mount({});
	const map = await getMap();
	await vi.waitUntil(() => map.isStyleLoaded(), { timeout: 10_000 });
	const message = page.getByText(/Run the analysis again/);
	addSource(map, 'open_space');
	addSource(map, 'mvt-poi');

	refuse(map, 'open_space', 'precondition_failed');
	refuse(map, 'mvt-poi', 'precondition_failed');
	await expect.element(message).toBeVisible();

	map.removeSource('mvt-poi');
	await new Promise((resolve) => map.once('idle', resolve));
	await expect.element(message).toBeVisible();
	map.removeSource('open_space');
	await expect.element(message).not.toBeInTheDocument();
});

test('a layer a run holds back is waited for in silence', async () => {
	expectConsoleOutput(/A map request failed/);
	const { getMap } = await mount({});
	const map = await getMap();
	await vi.waitUntil(() => map.isStyleLoaded(), { timeout: 10_000 });
	addSource(map, 'open_space');
	refuse(map, 'open_space', 'pipeline_running');
	await new Promise((resolve) => setTimeout(resolve, 200));
	// The one status there is, of the map itself, says nothing.
	expect(page.getByRole('status').element().textContent.trim()).toBe('');
});

test('a layer that failed says so until it draws, or leaves the map', async () => {
	expectConsoleOutput(/Map source .* failed/);
	const { getMap } = await mount({});
	const map = await getMap();
	await vi.waitUntil(() => map.isStyleLoaded(), { timeout: 10_000 });
	addSource(map, 'poi');
	addSource(map, 'network');
	await vi.waitUntil(() => map.isSourceLoaded('poi') && map.isSourceLoaded('network'));
	const message = page.getByText(/layer could not be loaded/);
	const fail = (sourceId: string) => {
		const url = `${window.location.origin}/api/v1/projects/p/layers/${sourceId}/geojson`;
		map.fire('error', { error: new AJAXError(403, 'Forbidden', url, new Blob([])), sourceId });
	};
	const load = (id: string) =>
		map.getSource<GeoJSONSource>(id)!.setData({ type: 'FeatureCollection', features: [] });

	fail('poi');
	await expect.element(message).toBeVisible();
	const other = new Promise((resolve) => map.once('idle', resolve));
	load('network');
	await other;
	await expect.element(message).toBeVisible();
	load('poi');
	await expect.element(message).not.toBeInTheDocument();

	fail('poi');
	await expect.element(message).toBeVisible();
	map.removeSource('poi');
	await expect.element(message).not.toBeInTheDocument();
});

test('a basemap that failed is fetched again on Try again', async () => {
	expectConsoleOutput(/basemap/i);
	const { getMap } = await mount({});
	const map = await getMap();
	await vi.waitUntil(() => map.isStyleLoaded(), { timeout: 10_000 });
	const url = 'https://tiles.openfreemap.org/planet';
	map.fire('error', { error: new AJAXError(403, 'Forbidden', url, new Blob([])) });
	const styles = vi.spyOn(map, 'setStyle');
	await page.getByRole('button', { name: 'Try again' }).click();
	await expect.element(page.getByText('The basemap could not be loaded.')).not.toBeInTheDocument();
	await expect.poll(() => styles.mock.calls.length).toBe(2);
});

test("MapLibre's own controls are named in the user's language", async () => {
	const locale = getLocale();
	overwriteGetLocale(() => 'es');
	// Wide: a phone's map has no zoom buttons.
	const [width, height] = [window.innerWidth, window.innerHeight];
	await page.viewport(1280, 720);
	try {
		target = document.createElement('div');
		target.style.cssText = 'width: 400px; height: 320px';
		document.body.append(target);
		await render(BaseMap, { target, props: { showNavigationControl: true } });
		await expect.element(page.getByRole('region', { name: m.map_title() })).toBeVisible();
		for (const name of [
			m.map_zoom_in(),
			m.map_zoom_out(),
			m.map_reset_north(),
			m.map_toggle_attribution()
		]) {
			await expect.element(page.getByLabelText(name, { exact: true })).toBeInTheDocument();
		}
	} finally {
		overwriteGetLocale(() => locale);
		await page.viewport(width, height);
	}
});
