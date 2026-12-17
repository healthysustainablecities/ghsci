import { flushSync } from 'svelte';
import { render } from 'vitest-browser-svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
	pickTopmost,
	sameFeature,
	type HoveredFeature,
	type HoverLayer,
	type QueriedFeature
} from './featureHover.svelte';
import FeatureHoverHarness from './FeatureHoverHarness.svelte';

// A map's shape: a resolved layer on top of a highlight-only one and the region.
const RESULT = 'result:fill';
const valueOf = (f: QueriedFeature) => {
	const v = f.properties?.v;
	return typeof v === 'number' ? { v } : null;
};
const LAYERS = new Map<string, HoverLayer>([
	[RESULT, { resolve: valueOf }],
	['grid_cell:fill', {}],
	['region:line', { tooltip: { title: 'Region', fields: [] } }]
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
			LAYERS
		);
		expect(picked).toMatchObject({
			layerId: RESULT,
			layer: LAYERS.get(RESULT),
			properties: { v: 7 }
		});
	});

	it('lets a result cell with nothing painted fall through to the layer below', () => {
		const picked = pickTopmost([hit(RESULT, 'c1'), hit('grid_cell:fill', 'c1')], LAYERS);
		expect(picked).toMatchObject({ layerId: 'grid_cell:fill', properties: { name: 'c1' } });
	});

	it('skips clusters and layers it was not given; nothing left is null', () => {
		const cluster = hit('region:line', 'k', { properties: { cluster: true } });
		expect(pickTopmost([cluster, hit('other:fill', 'x')], LAYERS)).toBeNull();
		expect(pickTopmost([], LAYERS)).toBeNull();
	});
});

describe('sameFeature', () => {
	const cell = (v: number): HoveredFeature => ({
		layerId: 'raster',
		layer: {},
		source: '',
		id: 9,
		properties: { v },
		lngLat: [5, 6]
	});

	it('the same cell with another value (a new run under the pin) is not the same card', () => {
		expect(sameFeature(cell(1), cell(1))).toBe(true);
		expect(sameFeature(cell(1), cell(2))).toBe(false);
	});
});

describe('createFeatureHover', () => {
	const handlers: Record<string, (e: unknown) => void> = {};
	// The canvas is the map's keyboard focus: its own listeners, apart from the map's.
	const keys: Record<string, (e: unknown) => void> = {};
	const canvas = {
		style: { cursor: '' },
		clientWidth: 100,
		clientHeight: 100,
		addEventListener: (ev: string, cb: (e: unknown) => void) => (keys[ev] = cb),
		removeEventListener: () => {}
	};
	// Where the last hit-test looked.
	let queried: unknown = null;
	// What the map draws: a hit-test returns what is drawn on the layers it asks for.
	let drawn: QueriedFeature[] = [];
	let sources = new Set<string>();
	// Registered, and not on the map yet.
	const absent = new Set<string>();
	// Whether every tile in view has arrived or failed; off while one hangs.
	let settled = true;
	// The style's layers, bottom to top.
	let order: string[] = [];
	// Where the map puts a place on screen, and what is at a point: a camera that
	// drifts (inertia, with no movestart of its own) moves the one from the other.
	let projected = { x: 1, y: 1 };
	let placeAt = (_point: { x: number; y: number }) => ({ lng: 5, lat: 6 });
	const setFeatureState = vi.fn();
	const removeFeatureState = vi.fn();
	const map = {
		on: (ev: string, cb: (e: unknown) => void) => (handlers[ev] = cb),
		off: (ev: string, cb: (e: unknown) => void) => {
			if (handlers[ev] === cb) delete handlers[ev];
		},
		getLayer: (id: string) => (absent.has(id) ? undefined : { id }),
		queryRenderedFeatures: (point: unknown, { layers }: { layers: string[] }) => {
			queried = point;
			return drawn.filter((f) => layers.includes(f.layer.id));
		},
		getCenter: () => ({ lng: 5, lat: 6 }),
		getCanvas: () => canvas,
		project: () => projected,
		unproject: (point: { x: number; y: number } | [number, number]) =>
			placeAt(Array.isArray(point) ? { x: point[0], y: point[1] } : point),
		getLayersOrder: () => order,
		getLayoutProperty: () => 'visible',
		// As MapLibre: every frame fires `render`, and only one drawn with every tile
		// in view settled fires `idle`.
		triggerRepaint: () => {
			handlers.render?.({});
			if (settled) handlers.idle?.({});
		},
		getSource: (id: string) => (sources.has(id) ? { id } : undefined),
		setFeatureState,
		removeFeatureState
	} as unknown as import('maplibre-gl').Map;
	const at = { point: { x: 1, y: 1 }, lngLat: { lng: 5, lat: 6 } };
	const move = () => handlers.mousemove(at);
	const click = () => handlers.click(at);
	// Reactive, as a map's registrations are.
	let layers = $state.raw<ReadonlyMap<string, HoverLayer>>(LAYERS);

	beforeEach(() => {
		drawn = [hit('region:line', 'r')];
		order = ['grid_cell:fill', 'raster', RESULT, 'region:line'];
		sources = new Set(['region', 'grid_cell', RESULT.split(':')[0]]);
		layers = LAYERS;
		settled = true;
		absent.clear();
		projected = { x: 1, y: 1 };
		placeAt = () => ({ lng: 5, lat: 6 });
		setFeatureState.mockClear();
		removeFeatureState.mockClear();
		// Run the rAF callback at once, and return 0 so the per-frame coalescing
		// flag resets and every move is hit-tested.
		vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => (cb(0), 0));
		vi.stubGlobal('cancelAnimationFrame', () => {});
	});
	afterEach(() => vi.unstubAllGlobals());

	const mount = () => render(FeatureHoverHarness, { map, layers: () => layers });

	it('is the one cursor writer: pointer on a card to pin, cleared on mouseout and movestart', async () => {
		const screen = await mount();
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

		// A highlight-only layer highlights, but there is nothing to click for.
		drawn = [hit('grid_cell:fill', 'c1')];
		move();
		await expect.element(hovered).toMatchTextContent(/^grid_cell:fill/);
		expect(canvas.style.cursor).toBe('');
	});

	it('hit-tests a still pointer again when the map settles', async () => {
		drawn = [hit(RESULT, 'c1', { properties: { v: 7, w: 3 } }), hit('region:line', 'r')];
		const screen = await mount();
		const hovered = screen.getByTestId('hovered');
		move();
		await expect.element(hovered).toHaveTextContent(`${RESULT} {"v":7}`);

		// Another metric painted on the same tiles: the value follows once it is drawn.
		layers = new Map(LAYERS).set(RESULT, { resolve: (f) => ({ v: f.properties?.w }) });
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
		const screen = await mount();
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

	it('a click pins a feature with a card; it outlives the pointer; a click on nothing to read unpins', async () => {
		const screen = await mount();
		const pinned = screen.getByTestId('pinned');
		click();
		await expect.element(pinned).toMatchTextContent(/^region:line/);
		handlers.mouseout({});
		handlers.movestart({});
		await expect.element(pinned).toMatchTextContent(/^region:line/);

		drawn = [hit('grid_cell:fill', 'c1')];
		click();
		await expect.element(pinned).toHaveTextContent('none');
	});

	it('Enter on the focused map pins what is drawn at its centre, and says when nothing is', async () => {
		const screen = await mount();
		const pinned = screen.getByTestId('pinned');
		const press = (key: string, extra: Partial<KeyboardEvent> = {}) =>
			keys.keydown({ key, defaultPrevented: false, preventDefault: () => {}, ...extra });

		press('Enter');
		await expect.element(pinned).toMatchTextContent(/^region:line/);
		expect(queried).toEqual([50, 50]);
		await expect.element(screen.getByTestId('missed')).toHaveTextContent('none');

		// Nothing to read there: the card closes, and the miss is said, not silent.
		drawn = [hit('grid_cell:fill', 'c1')];
		press('Enter');
		await expect.element(pinned).toHaveTextContent('none');
		await expect.element(screen.getByTestId('missed')).toHaveTextContent('nothing');

		// Any other key, or one a control already handled, is not a read.
		drawn = [hit('region:line', 'r')];
		press('a');
		press('Enter', { defaultPrevented: true });
		await expect.element(pinned).toHaveTextContent('none');
		// A click reads again, and the miss is forgotten.
		click();
		await expect.element(pinned).toMatchTextContent(/^region:line/);
		await expect.element(screen.getByTestId('missed')).toHaveTextContent('none');
	});

	it('a pin no longer drawn where it was clicked closes when the map settles', async () => {
		const screen = await mount();
		const pinned = screen.getByTestId('pinned');
		click();
		await expect.element(pinned).toMatchTextContent(/^region:line/);
		drawn = [];
		handlers.idle({});
		await expect.element(pinned).toHaveTextContent('none');
	});

	it('dismiss closes both cards, and the hover stays closed until the pointer moves', async () => {
		const screen = await mount();
		move();
		click();
		await expect.element(screen.getByTestId('pinned')).toMatchTextContent(/^region:line/);
		await screen.getByTestId('dismiss').click();
		await expect.element(screen.getByTestId('pinned')).toHaveTextContent('none');
		await expect.element(screen.getByTestId('hovered')).toHaveTextContent('none');
		handlers.idle({});
		await expect.element(screen.getByTestId('hovered')).toHaveTextContent('none');
		move();
		await expect.element(screen.getByTestId('hovered')).toMatchTextContent(/^region:line/);
	});

	it('highlights the hovered and pinned feature, and never writes to a source that is gone', async () => {
		const screen = await mount();
		click();
		await expect.element(screen.getByTestId('pinned')).toMatchTextContent(/^region:line/);
		expect(setFeatureState).toHaveBeenCalledWith(
			{ source: 'region', sourceLayer: undefined, id: 'r' },
			{ hover: true }
		);

		// Its layer hidden takes the source with it: closing the pin writes nothing.
		sources.delete('region');
		drawn = [];
		handlers.idle({});
		await expect.element(screen.getByTestId('pinned')).toHaveTextContent('none');
		expect(removeFeatureState).not.toHaveBeenCalled();
	});

	it('a placed layer answers in draw order, once its answer is ready', async () => {
		let ready = false;
		const at = vi.fn((lngLat: [number, number], wake: () => void) => {
			if (ready)
				return { id: 9, properties: { v: lngLat[0] }, outline: [[0, 0]] as [number, number][] };
			ready = true;
			setTimeout(wake);
			return undefined;
		});
		layers = new Map(LAYERS).set('raster', { tooltip: { fields: [] }, at });
		drawn = [hit('grid_cell:fill', 'c1')];
		const screen = await mount();
		const hovered = screen.getByTestId('hovered');
		// Not ready: the layer under it answers, then the raster once woken.
		move();
		await expect.element(hovered).toMatchTextContent(/^grid_cell:fill/);
		await expect.element(hovered).toHaveTextContent('raster {"v":5}');
		expect(at).toHaveBeenCalledWith([5, 6], expect.any(Function));
		// A feature drawn above it wins, and it is not asked.
		at.mockClear();
		drawn = [hit(RESULT, 'c1', { properties: { v: 7 } })];
		move();
		await expect.element(hovered).toHaveTextContent(`${RESULT} {"v":7}`);
		expect(at).not.toHaveBeenCalled();
		// A placed hit is outlined, never given feature-state.
		drawn = [];
		click();
		await expect.element(screen.getByTestId('pinned')).toHaveTextContent('raster {"v":5}');
		expect(setFeatureState).not.toHaveBeenCalledWith(expect.objectContaining({ source: '' }), {
			hover: true
		});
	});

	it('a click or Enter on a placed answer not ready waits for it, and never says nothing first', async () => {
		let ready = false;
		let wakeLater = () => {};
		const at = vi.fn((_lngLat: [number, number], wake: () => void) => {
			if (ready) return { id: 9, properties: { v: 1 }, outline: [] as [number, number][] };
			wakeLater = wake;
			return undefined;
		});
		layers = new Map(LAYERS).set('raster', { tooltip: { fields: [] }, at });
		drawn = [];
		const screen = await mount();
		const pinned = screen.getByTestId('pinned');
		const reads = screen.getByTestId('reads');
		const enter = () =>
			keys.keydown({ key: 'Enter', defaultPrevented: false, preventDefault: () => {} });

		// Pending: no card, no miss, no read yet.
		enter();
		handlers.idle({});
		await expect.element(reads).toHaveTextContent('0');
		await expect.element(screen.getByTestId('missed')).toHaveTextContent('none');
		await expect.element(pinned).toHaveTextContent('none');
		// The answer comes in: the read is made again, pinned and counted once.
		ready = true;
		wakeLater();
		await expect.element(pinned).toHaveTextContent('raster {"v":1}');
		await expect.element(reads).toHaveTextContent('1');
		handlers.idle({});
		await expect.element(reads).toHaveTextContent('1');

		// A click waits the same way; a camera move drops the wait.
		ready = false;
		await screen.getByTestId('dismiss').click();
		await expect.element(pinned).toHaveTextContent('none');
		click();
		handlers.movestart({});
		ready = true;
		handlers.idle({});
		await expect.element(pinned).toHaveTextContent('none');
		ready = false;
		click();
		ready = true;
		wakeLater();
		await expect.element(pinned).toHaveTextContent('raster {"v":1}');
		await expect.element(screen.getByTestId('missed')).toHaveTextContent('none');
	});

	it('a held read is made where it was clicked, however far the map drifted since', async () => {
		let ready = false;
		let wakeLater = () => {};
		const at = vi.fn((lngLat: [number, number], wake: () => void) => {
			if (!ready) {
				wakeLater = wake;
				return undefined;
			}
			return lngLat[0] === 5 ? { id: 9, properties: { v: 1 }, outline: [] } : null;
		});
		layers = new Map(LAYERS).set('raster', { tooltip: { fields: [] }, at });
		drawn = [];
		const screen = await mount();
		click(); // at (1, 1), which is (5, 6) now
		// Inertia carries the map on: (5, 6) is now at (40, 2), and (1, 1) elsewhere.
		projected = { x: 40, y: 2 };
		placeAt = (point) => (point.x === 40 ? { lng: 5, lat: 6 } : { lng: 0, lat: 0 });
		ready = true;
		wakeLater();
		await expect.element(screen.getByTestId('pinned')).toHaveTextContent('raster {"v":1}');
	});

	it("a pinned cell re-keyed to another run's raster shows that run's value", async () => {
		const cell = (v: number) => ({
			tooltip: { fields: [] },
			at: () => ({ id: 9, properties: { v }, outline: [] as [number, number][] })
		});
		layers = new Map(LAYERS).set('raster', cell(1));
		drawn = [];
		const screen = await mount();
		click();
		const pinned = screen.getByTestId('pinned');
		await expect.element(pinned).toHaveTextContent('raster {"v":1}');
		// A rerun is a new URL: a new registration, the same cell, its new value.
		layers = new Map(LAYERS).set('raster', cell(2));
		handlers.idle({});
		await expect.element(pinned).toHaveTextContent('raster {"v":2}');
	});

	describe('a place whose value could not be loaded', () => {
		// A raster's tile that fails until `recovered`: each read after `retryAt` asks
		// for it again, as `rasterHit` does.
		const RETRY = 5_000;
		let recovered = false;
		let retryAt = 0;
		let asked = 0;
		const broken = (v: number): HoverLayer => ({
			tooltip: { fields: [] },
			at: () => {
				if (recovered) return { id: 9, properties: { v }, outline: [] };
				if (Date.now() >= retryAt) {
					asked += 1;
					retryAt = Date.now() + RETRY;
				}
				return { retryAt };
			}
		});
		const cell = (v: number): HoverLayer => ({
			tooltip: { fields: [] },
			at: () => ({ id: 9, properties: { v }, outline: [] })
		});
		const enter = () =>
			keys.keydown({ key: 'Enter', defaultPrevented: false, preventDefault: () => {} });
		const text = (screen: Awaited<ReturnType<typeof mount>>, id: string) => {
			flushSync();
			return screen.getByTestId(id).element().textContent;
		};

		beforeEach(() => {
			vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] });
			recovered = false;
			retryAt = 0;
			asked = 0;
			drawn = [];
			order = ['raster:a', 'raster:b', ...order];
		});
		afterEach(() => vi.useRealTimers());

		it('Enter and a tap say so, never that there is nothing there', async () => {
			layers = new Map([['raster:a', broken(1)]]);
			const screen = await mount();
			enter();
			expect(text(screen, 'missed')).toBe('unavailable');
			expect(text(screen, 'reads')).toBe('1');
			click();
			expect(text(screen, 'missed')).toBe('unavailable');
			// Said again, as a second Enter is.
			expect(text(screen, 'reads')).toBe('2');
			recovered = true;
			click();
			expect(text(screen, 'missed')).toBe('none');
			expect(text(screen, 'pinned')).toBe('raster:a {"v":1}');
		});

		it('a layer under it is not read in its place', async () => {
			layers = new Map([
				['raster:a', broken(1)],
				['grid_cell:fill', { tooltip: { fields: [] } }]
			]);
			order = ['grid_cell:fill', 'raster:a'];
			drawn = [hit('grid_cell:fill', 'c1')];
			const screen = await mount();
			enter();
			expect(text(screen, 'pinned')).toBe('none');
			expect(text(screen, 'missed')).toBe('unavailable');
			// What it covers is known, so its hover card can be left out.
			expect(text(screen, 'over')).toMatch(/^grid_cell:fill/);
		});

		it('a still pointer gets its card once the tile can be had again', async () => {
			layers = new Map([['raster:a', broken(1)]]);
			const screen = await mount();
			move();
			expect(text(screen, 'hovered')).toBe('none');
			recovered = true;
			vi.advanceTimersByTime(RETRY - 1);
			expect(text(screen, 'hovered')).toBe('none');
			vi.advanceTimersByTime(1);
			expect(text(screen, 'hovered')).toBe('raster:a {"v":1}');
			expect(vi.getTimerCount()).toBe(0);
		});

		it('it is asked for again three times, then left until the pointer moves', async () => {
			layers = new Map([['raster:a', broken(1)]]);
			await mount();
			move();
			vi.advanceTimersByTime(20 * RETRY);
			expect(asked).toBe(1 + 3);
			expect(vi.getTimerCount()).toBe(0);
			move();
			expect(asked).toBe(1 + 3 + 1);
			expect(vi.getTimerCount()).toBe(1);
		});

		it('no retry outlives its layer, its pointer or the map', async () => {
			layers = new Map([['raster:a', broken(1)]]);
			const screen = await mount();
			move();
			expect(vi.getTimerCount()).toBe(1);
			layers = new Map();
			handlers.idle({});
			expect(vi.getTimerCount()).toBe(0);

			layers = new Map([['raster:a', broken(1)]]);
			move();
			expect(vi.getTimerCount()).toBe(1);
			handlers.mouseout({});
			handlers.idle({});
			expect(vi.getTimerCount()).toBe(0);

			move();
			expect(vi.getTimerCount()).toBe(1);
			await screen.unmount();
			expect(vi.getTimerCount()).toBe(0);
		});

		it('a pinned card waits for it, then reads the new value', async () => {
			layers = new Map([['raster:a', cell(1)]]);
			const screen = await mount();
			click();
			expect(text(screen, 'pinned')).toBe('raster:a {"v":1}');
			// A rerun: another raster, whose tile fails at first.
			layers = new Map([['raster:b', broken(2)]]);
			handlers.idle({});
			expect(text(screen, 'pinned')).toBe('raster:a {"v":1}');
			recovered = true;
			vi.advanceTimersByTime(RETRY);
			expect(text(screen, 'pinned')).toBe('raster:b {"v":2}');
			expect(vi.getTimerCount()).toBe(0);
		});

		it("a card of another run's raster closes when the new value never comes", async () => {
			layers = new Map([['raster:a', cell(1)]]);
			const screen = await mount();
			click();
			layers = new Map([['raster:b', broken(2)]]);
			handlers.idle({});
			vi.advanceTimersByTime(20 * RETRY);
			// Not left up as if it were current, and said.
			expect(text(screen, 'pinned')).toBe('none');
			expect(text(screen, 'missed')).toBe('unavailable');
			expect(vi.getTimerCount()).toBe(0);
		});

		it('a card of the raster still shown stays: its value is current', async () => {
			layers = new Map([['raster:a', cell(1)]]);
			const screen = await mount();
			click();
			layers = new Map([['raster:a', broken(1)]]);
			handlers.idle({});
			vi.advanceTimersByTime(20 * RETRY);
			expect(text(screen, 'pinned')).toBe('raster:a {"v":1}');
			expect(vi.getTimerCount()).toBe(0);
		});

		it('the message is for its place, until the value there can be read or it is closed', async () => {
			layers = new Map([['raster:a', broken(1)]]);
			const screen = await mount();
			click();
			expect(text(screen, 'missedAt')).toBe('[5,6]');
			// Asked for again, still failing: the message stays.
			vi.advanceTimersByTime(RETRY);
			handlers.idle({});
			expect(text(screen, 'missed')).toBe('unavailable');
			recovered = true;
			handlers.idle({});
			expect(text(screen, 'missed')).toBe('none');

			recovered = false;
			click();
			expect(text(screen, 'missed')).toBe('unavailable');
			(screen.getByTestId('unpin').element() as HTMLElement).click();
			expect(text(screen, 'missed')).toBe('none');
		});

		it("a card says it is being updated from the moment its raster is another run's", async () => {
			layers = new Map([['raster:a', cell(1)]]);
			const screen = await mount();
			click();
			expect(text(screen, 'updating')).toBe('false');
			layers = new Map([['raster:b', broken(2)]]);
			expect(text(screen, 'updating')).toBe('true');
			handlers.idle({});
			expect(text(screen, 'updating')).toBe('true');
			recovered = true;
			vi.advanceTimersByTime(RETRY);
			expect(text(screen, 'pinned')).toBe('raster:b {"v":2}');
			expect(text(screen, 'updating')).toBe('false');
		});
	});

	describe('while a tile in view hangs, so the map is never idle', () => {
		// As `rasterHit`: a tile asked for hangs until its request times out, then may
		// be asked for again.
		const TIMEOUT = 10_000;
		const RETRY = 5_000;
		let asked = 0;
		let calls = 0;
		const hanging = (): HoverLayer => {
			let waiting: (() => void)[] | null = null;
			let retryAt: number | undefined;
			return {
				tooltip: { fields: [] },
				at: (_lngLat, wake) => {
					calls += 1;
					if (retryAt !== undefined && Date.now() < retryAt) return { retryAt };
					retryAt = undefined;
					if (!waiting) {
						asked += 1;
						waiting = [];
						setTimeout(() => {
							const woken = waiting!;
							waiting = null;
							retryAt = Date.now() + RETRY;
							for (const waiter of new Set(woken)) waiter();
						}, TIMEOUT);
					}
					waiting.push(wake);
					return undefined;
				}
			};
		};
		const cell = (v: number): HoverLayer => ({
			tooltip: { fields: [] },
			at: () => ({ id: 9, properties: { v }, outline: [] })
		});
		const text = (screen: Awaited<ReturnType<typeof mount>>, id: string) => {
			flushSync();
			return screen.getByTestId(id).element().textContent;
		};
		const frame = () => {
			flushSync();
			map.triggerRepaint();
		};

		beforeEach(() => {
			vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] });
			asked = 0;
			calls = 0;
			drawn = [];
			settled = false;
			order = ['raster:a', 'raster:b', ...order];
		});
		afterEach(() => vi.useRealTimers());

		it('a click is answered once its own tile times out', async () => {
			layers = new Map([['raster:a', hanging()]]);
			const screen = await mount();
			click();
			vi.advanceTimersByTime(TIMEOUT - 1);
			expect(text(screen, 'missed')).toBe('none');
			vi.advanceTimersByTime(1);
			expect(text(screen, 'missed')).toBe('unavailable');
		});

		it('a pinned card asks for the new raster at once, and closes when it never comes', async () => {
			layers = new Map([['raster:a', cell(1)]]);
			const screen = await mount();
			click();
			layers = new Map([['raster:b', hanging()]]);
			frame();
			expect(asked).toBe(1);
			expect(text(screen, 'updating')).toBe('true');
			// The first ask and three more, each timing out.
			vi.advanceTimersByTime(4 * TIMEOUT + 3 * RETRY - 1);
			expect(text(screen, 'pinned')).toBe('raster:a {"v":1}');
			vi.advanceTimersByTime(1);
			expect(asked).toBe(4);
			expect(text(screen, 'pinned')).toBe('none');
			expect(text(screen, 'missed')).toBe('unavailable');
			expect(vi.getTimerCount()).toBe(0);
		});

		it('frames alone ask nothing again', async () => {
			layers = new Map([['raster:a', cell(1)]]);
			await mount();
			click();
			layers = new Map([['raster:b', hanging()]]);
			frame();
			const before = calls;
			for (let i = 0; i < 10; i += 1) frame();
			expect(calls).toBe(before);
		});

		it('a new raster not drawn yet is waited for, not read as nothing', async () => {
			layers = new Map([['raster:a', cell(1)]]);
			const screen = await mount();
			click();
			layers = new Map([['raster:b', cell(2)]]);
			absent.add('raster:b');
			frame();
			expect(text(screen, 'pinned')).toBe('raster:a {"v":1}');
			absent.clear();
			frame();
			expect(text(screen, 'pinned')).toBe('raster:b {"v":2}');
		});

		it('in the gap before it is drawn, nothing under it is read in its place', async () => {
			// Registered at once, its place known by the layer it goes under.
			const coming: HoverLayer = { ...cell(2), beforeId: 'mark' };
			order = ['ndvi', 'raster:a', 'mark'];
			layers = new Map([
				['ndvi', cell(7)],
				['raster:a', cell(1)]
			]);
			settled = true;
			const screen = await mount();
			click();
			move();
			layers = new Map([
				['ndvi', cell(7)],
				['raster:b', coming]
			]);
			absent.add('raster:b');
			order = ['ndvi', 'mark'];
			frame();
			expect(text(screen, 'pinned')).toBe('raster:a {"v":1}');
			expect(text(screen, 'updating')).toBe('true');
			// A hover is never an old value: what is under the pin is known, so its
			// hover card can be left out.
			expect(text(screen, 'hovered')).toBe('ndvi {"v":7}');
			expect(text(screen, 'over')).toBe('ndvi {"v":7}');
			absent.clear();
			order = ['ndvi', 'raster:b', 'mark'];
			settled = false;
			frame();
			expect(text(screen, 'pinned')).toBe('raster:b {"v":2}');
			expect(text(screen, 'over')).toBe('none');
		});

		it('a raster still to come under the one shown does not hold a read back', async () => {
			order = ['under', 'raster:a', 'mark'];
			absent.add('ndvi');
			layers = new Map([
				['ndvi', { ...cell(7), beforeId: 'under' }],
				['raster:a', cell(1)]
			]);
			const screen = await mount();
			click();
			expect(text(screen, 'pinned')).toBe('raster:a {"v":1}');
		});

		it('a card whose layer is hidden closes, whatever hangs under it', async () => {
			const under = { ...hanging(), slot: 'ndvi_year', beforeId: 'under' };
			order = ['ndvi', 'under', 'raster:a', 'mark'];
			layers = new Map([
				['ndvi', under],
				['raster:a', { ...cell(1), slot: 'result', beforeId: 'mark' }]
			]);
			const screen = await mount();
			click();
			expect(text(screen, 'pinned')).toBe('raster:a {"v":1}');
			layers = new Map([['ndvi', under]]);
			expect(text(screen, 'pinned')).toBe('none');
		});

		it('a card whose layer gives way to another input raster closes', async () => {
			// Every input raster goes under the same layer: only the slot tells them apart.
			const input = (slot: string, layer: HoverLayer) => ({ ...layer, slot, beforeId: 'mark' });
			layers = new Map([['raster:a', input('population', cell(1))]]);
			const screen = await mount();
			click();
			// Another run's raster of the same layer is waited for.
			layers = new Map([['raster:b', input('population', hanging())]]);
			expect(text(screen, 'pinned')).toBe('raster:a {"v":1}');
			expect(text(screen, 'updating')).toBe('true');
			layers = new Map([['ndvi', input('ndvi_year', cell(7))]]);
			expect(text(screen, 'pinned')).toBe('none');
			frame();
			expect(text(screen, 'pinned')).toBe('none');
		});

		it('what lies under a card being updated is known before the map settles', async () => {
			// A park under an area, and no raster there.
			const park: [string, HoverLayer] = ['park:fill', { tooltip: { fields: [] } }];
			order = ['park:fill', 'area:fill'];
			layers = new Map([park, ['area:fill', { tooltip: { fields: [] } }]]);
			drawn = [hit('area:fill', 'a'), hit('park:fill', 'p')];
			const screen = await mount();
			click();
			move();
			expect(text(screen, 'pinned')).toMatch(/^area:fill/);
			// The areas are switched off: the pointer is over the park, whose card would
			// cover the pinned one.
			layers = new Map([park]);
			drawn = [hit('park:fill', 'p')];
			frame();
			expect(text(screen, 'updating')).toBe('true');
			expect(text(screen, 'hovered')).toMatch(/^park:fill/);
			expect(text(screen, 'over')).toMatch(/^park:fill/);
		});

		describe("a pinned raster card closes, and never becomes another layer's", () => {
			const none: HoverLayer = { tooltip: { fields: [] }, at: () => null };
			const result = (layer: HoverLayer) => ({ ...layer, slot: 'result', beforeId: 'mark' });
			const ndvi = (layer: HoverLayer) => ({ ...layer, slot: 'ndvi_year', beforeId: 'under' });

			beforeEach(() => {
				order = ['ndvi', 'under', 'raster:a', 'raster:b', 'mark', 'region:line'];
			});

			it.each([
				['has a value', () => cell(7)],
				['hangs', hanging]
			])(
				'when the new metric has no value there and the input under it %s',
				async (_name, under) => {
					const input = ndvi(under());
					layers = new Map([
						['ndvi', input],
						['raster:a', result(cell(1))]
					]);
					const screen = await mount();
					click();
					expect(text(screen, 'pinned')).toBe('raster:a {"v":1}');
					layers = new Map([
						['ndvi', input],
						['raster:b', result(none)]
					]);
					frame();
					expect(text(screen, 'pinned')).toBe('none');
					expect(text(screen, 'missed')).toBe('none');
				}
			);

			it('an input card closes when its new run has no value, though the result over it hangs', async () => {
				layers = new Map([['ndvi', ndvi(cell(7))]]);
				const screen = await mount();
				click();
				expect(text(screen, 'pinned')).toBe('ndvi {"v":7}');
				order = ['ndvi:b', ...order];
				layers = new Map([
					['ndvi:b', ndvi(none)],
					['raster:b', result(hanging())]
				]);
				frame();
				expect(text(screen, 'pinned')).toBe('none');
				expect(text(screen, 'missed')).toBe('none');
			});

			it('when another layer is drawn over it', async () => {
				const region = LAYERS.get('region:line')!;
				layers = new Map([['raster:a', result(cell(1))]]);
				const screen = await mount();
				click();
				expect(text(screen, 'pinned')).toBe('raster:a {"v":1}');
				layers = new Map([
					['raster:a', result(cell(1))],
					['region:line', region]
				]);
				drawn = [hit('region:line', 'r')];
				frame();
				expect(text(screen, 'pinned')).toBe('none');
			});
		});

		describe("a pinned area card, its layer still on, never becomes another layer's", () => {
			const area = (key: string): HoverLayer => ({
				tooltip: { fields: [] },
				resolve: (f) => (f.properties?.[key] == null ? null : { v: f.properties[key] })
			});
			const place = (id = 'area:fill') => hit(id, 'a', { properties: { one: 1, two: 2 } });

			beforeEach(() => {
				order = ['ndvi', 'area:fill', 'area:outline'];
				drawn = [place()];
			});

			it.each([
				['has a value', () => cell(7)],
				['hangs', hanging]
			])(
				'it closes when the new measure has no value there and the raster under it %s',
				async (_name, under) => {
					const ndvi = { ...under(), slot: 'ndvi_year' };
					layers = new Map([
						['ndvi', ndvi],
						['area:fill', area('one')]
					]);
					const screen = await mount();
					click();
					expect(text(screen, 'pinned')).toBe('area:fill {"v":1}');
					layers = new Map([
						['ndvi', ndvi],
						['area:fill', area('none')]
					]);
					settled = true;
					frame();
					expect(text(screen, 'pinned')).toBe('none');
					expect(text(screen, 'missed')).toBe('none');
				}
			);

			it('it waits for its new values, then shows them', async () => {
				const ndvi = { ...cell(7), slot: 'ndvi_year' };
				layers = new Map([
					['ndvi', ndvi],
					['area:fill', area('one')]
				]);
				const screen = await mount();
				click();
				layers = new Map([
					['ndvi', ndvi],
					['area:fill', area('two')]
				]);
				drawn = [];
				frame();
				expect(text(screen, 'pinned')).toBe('area:fill {"v":1}');
				drawn = [place()];
				settled = true;
				frame();
				expect(text(screen, 'pinned')).toBe('area:fill {"v":2}');
			});

			it('it stays when a zoom puts its outline where its fill was', async () => {
				layers = new Map([
					['area:fill', area('one')],
					['area:outline', area('one')]
				]);
				const screen = await mount();
				click();
				drawn = [place('area:outline'), place()];
				settled = true;
				frame();
				expect(text(screen, 'pinned')).toBe('area:outline {"v":1}');
			});
		});

		it('a read waiting for a raster that cannot be had is answered', async () => {
			layers = new Map([['raster:a', { tooltip: { fields: [] }, at: () => undefined }]]);
			const screen = await mount();
			keys.keydown({ key: 'Enter', defaultPrevented: false, preventDefault: () => {} });
			expect(text(screen, 'missed')).toBe('none');
			layers = new Map();
			expect(text(screen, 'missed')).toBe('nothing');
		});

		it('a half-loaded frame does not close the card of a hit-tested feature', async () => {
			let wake: (() => void) | null = null;
			layers = new Map(LAYERS).set('raster:a', {
				at: (_lngLat, woken) => (wake ? null : ((wake = woken), undefined))
			});
			order = ['raster:a', 'region:line'];
			drawn = [hit('region:line', 'r')];
			const screen = await mount();
			click();
			expect(text(screen, 'pinned')).toMatch(/^region:line/);
			// Its tiles are being replaced, and the raster below has nothing there.
			drawn = [];
			move();
			wake!();
			expect(text(screen, 'pinned')).toMatch(/^region:line/);
			settled = true;
			frame();
			expect(text(screen, 'pinned')).toBe('none');
		});

		it("another metric's area card gives way to the raster shown instead", async () => {
			drawn = [hit('region:line', 'r')];
			const screen = await mount();
			click();
			layers = new Map([['raster:a', hanging()]]);
			drawn = [];
			frame();
			expect(text(screen, 'pinned')).toMatch(/^region:line/);
			expect(text(screen, 'updating')).toBe('true');
			vi.advanceTimersByTime(4 * TIMEOUT + 3 * RETRY);
			expect(text(screen, 'pinned')).toBe('none');
			expect(text(screen, 'missed')).toBe('unavailable');
		});

		it('an answer after the map is gone does nothing', async () => {
			layers = new Map([['raster:a', hanging()]]);
			const screen = await mount();
			click();
			await screen.unmount();
			calls = 0;
			vi.advanceTimersByTime(TIMEOUT);
			expect(calls).toBe(0);
		});
	});
});
