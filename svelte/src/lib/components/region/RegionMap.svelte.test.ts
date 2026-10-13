// Terra Draw on a REAL MapLibre map. RegionDrawControl.svelte.test.ts fakes the
// drawing engine; this proves the adapter attaches to the MapLibre we ship and a
// box drawn with the pointer comes back as a region. It imports `app.css` because
// the map's height comes from Tailwind, and swaps the basemap for an empty style
// so nothing leaves the machine.
import '../../../app.css';
import { page } from 'vitest/browser';
import { render } from 'vitest-browser-svelte';
import { afterEach, expect, test, vi } from 'vitest';

vi.mock('#lib/components/map/basemap.js', async (importOriginal) => {
	const actual = await importOriginal<typeof import('#lib/components/map/basemap.js')>();
	// One empty style per theme, so a theme flip is a real style swap.
	const emptyStyle = {
		light: { version: 8, name: 'light', sources: {}, layers: [] },
		dark: { version: 8, name: 'dark', sources: {}, layers: [] }
	};
	return {
		...actual,
		defaultBasemapStyleFor: (theme: 'light' | 'dark') => ({
			...actual.defaultBasemapStyleFor(theme),
			url: emptyStyle[theme] as unknown as string
		})
	};
});

import RegionMap from './RegionMap.svelte';
import { themeStore } from '#lib/stores/theme.svelte.js';

let target: HTMLDivElement | undefined;

afterEach(() => {
	target?.remove();
	themeStore.setMode('system');
});

// Under a second on an idle machine; past the default 15 s on a CI runner shared
// by four runs, where the map renders WebGL without a GPU and every click is a
// round trip to the browser driver taking seconds. Each wait below runs until
// this deadline, so a real break still fails naming the step it waited on.
test('a box drawn on the real map comes back as an ordered bbox region', async () => {
	// Inside the tester's default 414 px-wide viewport: a pointer action outside
	// it dispatches nothing.
	target = document.createElement('div');
	target.style.cssText = 'width: 400px; height: 320px';
	document.body.append(target);
	const ondrawn = vi.fn();
	await render(RegionMap, { target, props: { ondrawn } });

	// Enabled once the map exists.
	const drawBox = page.getByRole('button', { name: 'Draw a box' });
	await expect.element(drawBox).toBeEnabled();
	// terra-draw adds its layers when it attaches, which throws before the style
	// has loaded and drops out of draw mode: arm the tool after the first `idle`.
	const map = await vi.waitUntil(() => document.querySelector<HTMLElement>('.maplibregl-map'));
	await expect.element(page.elementLocator(map)).toHaveAttribute('data-idle-count');

	const canvasElement = await vi.waitUntil(() =>
		map.querySelector<HTMLCanvasElement>('canvas.maplibregl-canvas')
	);
	const canvas = page.elementLocator(canvasElement);
	// terra-draw attaches asynchronously on activation, and its rectangle mode
	// sets the crosshair when it starts listening. Nothing clears it when an
	// engine stops, so this does: the next wait then needs a fresh start.
	const engineListening = async () => {
		await expect.element(canvas).toHaveStyle({ cursor: 'crosshair' });
		canvasElement.style.removeProperty('cursor');
	};

	await drawBox.click();
	await engineListening();
	await canvas.click({ position: { x: 100, y: 100 } });
	await canvas.click({ position: { x: 300, y: 240 } });
	await expect.poll(() => ondrawn.mock.calls.length).toBe(1);

	const [region] = ondrawn.mock.calls[0];
	expect(region.kind).toBe('bounds');
	const [west, south, east, north] = region.bbox;
	expect(west).toBeLessThan(east);
	expect(south).toBeLessThan(north);

	// A theme flip swaps the basemap style, which takes every hand-added source and
	// layer with it, terra-draw's included. A tool armed across the swap still
	// draws, on the engine that attaches to the new style.
	await drawBox.click();
	await engineListening();
	themeStore.setMode(themeStore.resolved === 'dark' ? 'light' : 'dark');
	await engineListening();
	await canvas.click({ position: { x: 120, y: 120 } });
	await canvas.click({ position: { x: 280, y: 220 } });
	await expect.poll(() => ondrawn.mock.calls.length).toBe(2);
}, 60_000);
