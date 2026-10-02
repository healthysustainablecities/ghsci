import { render } from 'vitest-browser-svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { pickTopmost, type HoverLayer, type QueriedFeature } from './featureHover.svelte';
import FeatureHoverHarness from './FeatureHoverHarness.svelte';

// The results map's shape: result cells on top of an input grid and the region.
const RESULT = 'result-mvt-grid_cell:fill';
const valueOf = (f: QueriedFeature) => {
	const v = f.state?.v;
	return typeof v === 'number' ? { v } : null;
};
const LAYERS = new Map<string, HoverLayer>([
	[RESULT, { slug: 'grid_cell', nativeMinZoom: 12, resolve: valueOf }],
	['grid_cell:fill', { slug: 'grid_cell', nativeMinZoom: 12 }],
	['region:line', { slug: 'region' }]
]);
const hit = (layer: string, id: string, extra: Partial<QueriedFeature> = {}): QueriedFeature => ({
	layer: { id: layer },
	source: layer.split(':')[0],
	id,
	properties: { name: id },
	...extra
});

describe('pickTopmost', () => {
	it('takes the topmost hit: a painted result cell over the input layers', () => {
		const picked = pickTopmost(
			[
				hit(RESULT, 'c1', { state: { v: 7 } }),
				hit('grid_cell:fill', 'c1'),
				hit('region:line', 'r')
			],
			LAYERS,
			14
		);
		expect(picked).toMatchObject({ layerId: RESULT, slug: 'grid_cell', properties: { v: 7 } });
	});

	it('lets a result cell with nothing painted fall through to the layer below', () => {
		const picked = pickTopmost([hit(RESULT, 'c1'), hit('grid_cell:fill', 'c1')], LAYERS, 14);
		expect(picked).toMatchObject({ layerId: 'grid_cell:fill', properties: { name: 'c1' } });
	});

	it('treats aggregate blocks as a miss, down to a layer with no pyramid', () => {
		const hits = [
			hit(RESULT, 'c1', { state: { v: 7 } }),
			hit('grid_cell:fill', 'c1'),
			hit('region:line', 'r')
		];
		expect(pickTopmost(hits, LAYERS, 11)?.layerId).toBe('region:line');
		expect(pickTopmost(hits, LAYERS, 12)?.layerId).toBe(RESULT);
	});

	it('skips clusters and layers it was not given; nothing left is null', () => {
		const cluster = hit('region:line', 'k', { properties: { cluster: true } });
		expect(pickTopmost([cluster, hit('other:fill', 'x')], LAYERS, 14)).toBeNull();
		expect(pickTopmost([], LAYERS, 14)).toBeNull();
	});
});

describe('createFeatureHover', () => {
	const handlers: Record<string, (e: unknown) => void> = {};
	const canvas = { style: { cursor: '' } };
	const map = {
		on: (ev: string, cb: (e: unknown) => void) => (handlers[ev] = cb),
		off: () => {},
		getLayer: (id: string) => ({ id }),
		queryRenderedFeatures: () => [hit('region:line', 'r')],
		getCanvas: () => canvas,
		getZoom: () => 14
	} as unknown as import('maplibre-gl').Map;
	const move = () => handlers.mousemove({ point: { x: 1, y: 1 }, lngLat: { lng: 5, lat: 6 } });

	beforeEach(() => {
		// Run the rAF callback at once, and return 0 so the per-frame coalescing
		// flag resets and every move is hit-tested.
		vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => (cb(0), 0));
		vi.stubGlobal('cancelAnimationFrame', () => {});
	});
	afterEach(() => vi.unstubAllGlobals());

	it('is the one cursor writer: pointer on a hit, cleared on mouseout and movestart', async () => {
		const screen = await render(FeatureHoverHarness, { map, layers: LAYERS });
		const hovered = screen.getByTestId('hovered');

		move();
		await expect.element(hovered).toMatchTextContent(/^region:line/);
		expect(canvas.style.cursor).toBe('pointer');
		handlers.mouseout({});
		await expect.element(hovered).toHaveTextContent('none');
		expect(canvas.style.cursor).toBe('');

		move();
		await expect.element(hovered).toMatchTextContent(/^region:line/);
		handlers.movestart({});
		await expect.element(hovered).toHaveTextContent('none');
		expect(canvas.style.cursor).toBe('');
	});

	it('drops the hover when a layer is hidden, not when the same layers recompute', async () => {
		const screen = await render(FeatureHoverHarness, { map, layers: LAYERS });
		const hovered = screen.getByTestId('hovered');
		move();
		await expect.element(hovered).toMatchTextContent(/^region:line/);

		await screen.rerender({ layers: new Map(LAYERS) });
		await expect.element(hovered).toMatchTextContent(/^region:line/);

		const hidden = new Map(LAYERS);
		hidden.delete(RESULT);
		await screen.rerender({ layers: hidden });
		await expect.element(hovered).toHaveTextContent('none');
	});
});
