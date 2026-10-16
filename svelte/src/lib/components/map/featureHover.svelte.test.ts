import { render } from 'vitest-browser-svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { pickTopmost, type HoverLayer, type QueriedFeature } from './featureHover.svelte';
import FeatureHoverHarness from './FeatureHoverHarness.svelte';

// The results map's shape: result cells (one slot of the double buffer) on top
// of an input grid and the region.
const RESULT = 'result-mvt-grid_cell-0:fill';
const valueOf = (f: QueriedFeature) => {
	const v = f.properties?.v;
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
				hit(RESULT, 'c1', { properties: { v: 7 } }),
				hit('grid_cell:fill', 'c1'),
				hit('region:line', 'r')
			],
			LAYERS,
			14
		);
		expect(picked).toMatchObject({
			layerId: RESULT,
			slug: 'grid_cell',
			properties: { v: 7 },
			aggregate: false
		});
	});

	it('lets a result cell with nothing painted fall through to the layer below', () => {
		const picked = pickTopmost([hit(RESULT, 'c1'), hit('grid_cell:fill', 'c1')], LAYERS, 14);
		expect(picked).toMatchObject({ layerId: 'grid_cell:fill', properties: { name: 'c1' } });
	});

	it('marks a hit below the native zoom as an overview block, and still reports it', () => {
		const block = [hit(RESULT, 'c1', { properties: { v: 7 } }), hit('region:line', 'r')];
		expect(pickTopmost(block, LAYERS, 11)).toMatchObject({
			layerId: RESULT,
			properties: { v: 7 },
			aggregate: true
		});
		expect(pickTopmost(block, LAYERS, 12)?.aggregate).toBe(false);
		// A layer with no pyramid is never a block.
		expect(pickTopmost([hit('region:line', 'r')], LAYERS, 3)?.aggregate).toBe(false);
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
	// What the map draws: a hit-test returns what is drawn on the layers it asks for.
	let drawn: QueriedFeature[] = [];
	const map = {
		on: (ev: string, cb: (e: unknown) => void) => (handlers[ev] = cb),
		off: () => {},
		getLayer: (id: string) => ({ id }),
		queryRenderedFeatures: (_point: unknown, { layers }: { layers: string[] }) =>
			drawn.filter((f) => layers.includes(f.layer.id)),
		getCanvas: () => canvas,
		getZoom: () => 14
	} as unknown as import('maplibre-gl').Map;
	const move = () => handlers.mousemove({ point: { x: 1, y: 1 }, lngLat: { lng: 5, lat: 6 } });

	let layers: ReadonlyMap<string, HoverLayer> = LAYERS;

	beforeEach(() => {
		drawn = [hit('region:line', 'r')];
		layers = LAYERS;
		// Run the rAF callback at once, and return 0 so the per-frame coalescing
		// flag resets and every move is hit-tested.
		vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => (cb(0), 0));
		vi.stubGlobal('cancelAnimationFrame', () => {});
	});
	afterEach(() => vi.unstubAllGlobals());

	it('is the one cursor writer: pointer on a hit, cleared on mouseout and movestart', async () => {
		const screen = await render(FeatureHoverHarness, { map, layers: () => layers });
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

		// A pointer that left, or a camera that moved, leaves nothing to hit-test.
		handlers.idle({});
		await expect.element(hovered).toHaveTextContent('none');
	});

	it('hit-tests a still pointer again when the map settles', async () => {
		drawn = [hit(RESULT, 'c1', { properties: { v: 7, w: 3 } }), hit('region:line', 'r')];
		const screen = await render(FeatureHoverHarness, { map, layers: () => layers });
		const hovered = screen.getByTestId('hovered');
		move();
		await expect.element(hovered).toHaveTextContent(`${RESULT} {"v":7}`);

		// Another metric painted on the same tiles: the value follows once it is drawn.
		layers = new Map(LAYERS).set(RESULT, {
			slug: 'grid_cell',
			resolve: (f) => ({ v: f.properties?.w })
		});
		handlers.idle({});
		await expect.element(hovered).toHaveTextContent(`${RESULT} {"v":3}`);

		// The result surface hidden: the layer under it answers.
		const hidden = new Map(LAYERS);
		hidden.delete(RESULT);
		layers = hidden;
		handlers.idle({});
		await expect.element(hovered).toMatchTextContent(/^region:line/);

		// Nothing drawn under the pointer any more.
		drawn = [];
		handlers.idle({});
		await expect.element(hovered).toHaveTextContent('none');
		expect(canvas.style.cursor).toBe('');
	});

	it('changes nothing when the map settles on the same hit', async () => {
		const screen = await render(FeatureHoverHarness, { map, layers: () => layers });
		move();
		await expect.element(screen.getByTestId('hovered')).toMatchTextContent(/^region:line/);
		const updates = screen.getByTestId('updates');
		const before = updates.element().textContent;

		// The highlight a new hover writes renders a frame, and its idle hit-tests again:
		// a new value each time would loop.
		handlers.idle({});
		handlers.idle({});
		await new Promise((done) => setTimeout(done, 50));
		expect(updates.element().textContent).toBe(before);
	});
});
