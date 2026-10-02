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
	const emptyStyle = { version: 8, sources: {}, layers: [] };
	return {
		...actual,
		defaultBasemapStyleFor: (theme: 'light' | 'dark') => ({
			...actual.defaultBasemapStyleFor(theme),
			url: emptyStyle as unknown as string
		})
	};
});

import RegionMap from './RegionMap.svelte';

let target: HTMLDivElement | undefined;

afterEach(() => {
	target?.remove();
});

test('a box drawn on the real map comes back as an ordered bbox region', async () => {
	// Inside the tester's default 414 px-wide viewport: a pointer action outside
	// it dispatches nothing.
	target = document.createElement('div');
	target.style.cssText = 'width: 400px; height: 320px';
	document.body.append(target);
	const ondrawn = vi.fn();
	await render(RegionMap, { target, props: { ondrawn } });

	// Enabled once MapPreview hands over the live map.
	const drawBox = page.getByRole('button', { name: 'Draw a box' });
	await expect.element(drawBox).toBeEnabled();
	await drawBox.click();

	const canvas = page.elementLocator(
		await vi.waitUntil(() => document.querySelector<HTMLCanvasElement>('canvas.maplibregl-canvas'))
	);
	// terra-draw attaches asynchronously on first activation: retry the opening
	// corner until the engine is listening, then close the box.
	await expect
		.poll(async () => {
			await canvas.click({ position: { x: 100, y: 100 } });
			await canvas.click({ position: { x: 300, y: 240 } });
			return ondrawn.mock.calls.length;
		})
		.toBeGreaterThan(0);

	const [region] = ondrawn.mock.calls[0];
	expect(region.kind).toBe('bounds');
	const [west, south, east, north] = region.bbox;
	expect(west).toBeLessThan(east);
	expect(south).toBeLessThan(north);
});
