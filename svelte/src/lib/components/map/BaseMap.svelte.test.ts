// The "Map display" menu on a REAL MapLibre map (empty style: nothing leaves the
// machine). Imports app.css because the map's height comes from Tailwind.
import '../../../app.css';
import { page } from 'vitest/browser';
import { render } from 'vitest-browser-svelte';
import type { Map as MlMap } from 'maplibre-gl';
import { afterEach, expect, test, vi } from 'vitest';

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

import BaseMapHarness from './BaseMapHarness.svelte';

let target: HTMLDivElement | undefined;
afterEach(() => target?.remove());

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
