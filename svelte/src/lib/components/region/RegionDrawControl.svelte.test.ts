import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

// A fake drawing engine: the real one needs a live MapLibre canvas, and what
// this component actually owns is the geometry → region mapping.
const { state } = vi.hoisted(() => ({
	state: {
		finish: null as ((id: string) => void) | null,
		snapshot: null as unknown,
		modes: [] as string[],
		started: 0,
		stopped: 0
	}
}));

vi.mock('terra-draw', () => ({
	TerraDraw: class {
		start() {
			state.started += 1;
		}
		stop() {
			state.stopped += 1;
		}
		setMode(next: string) {
			state.modes.push(next);
		}
		on(event: string, cb: (id: string) => void) {
			if (event === 'finish') state.finish = cb;
		}
		getSnapshotFeature() {
			return state.snapshot;
		}
	},
	TerraDrawRectangleMode: class {},
	TerraDrawPolygonMode: class {}
}));
vi.mock('terra-draw-maplibre-gl-adapter', () => ({
	TerraDrawMapLibreGLAdapter: class {}
}));

import RegionDrawControl from './RegionDrawControl.svelte';

const square = {
	type: 'Feature',
	geometry: {
		type: 'Polygon',
		coordinates: [
			[
				[7.7, 45.1],
				[7.6, 45.1],
				[7.6, 45.0],
				[7.7, 45.0],
				[7.7, 45.1]
			]
		]
	}
};

/** Just enough MapLibre for the control: it listens for `style.load` so it can
 *  re-attach after a theme flip wipes the adapter's layers. */
function fakeMap() {
	const listeners = new Set<() => void>();
	return {
		on: (event: string, cb: () => void) => {
			if (event === 'style.load') listeners.add(cb);
		},
		off: (event: string, cb: () => void) => listeners.delete(cb),
		reloadStyle: () => listeners.forEach((cb) => cb())
	};
}

async function mount(props: Record<string, unknown> = {}) {
	return await render(RegionDrawControl, {
		props: { map: fakeMap(), ondrawn: props.ondrawn ?? vi.fn(), ...props } as never
	});
}

beforeEach(() => {
	state.finish = null;
	state.snapshot = null;
	state.modes = [];
	state.started = 0;
	state.stopped = 0;
});

test('a finished box becomes an ordered bbox region, not GeoJSON', async () => {
	// A rectangle IS a bbox: saying so keeps the backend's lon/lat validator and a
	// config a human can read. The drawn ring starts at its top-right corner, so
	// this also pins that the bbox is derived, not copied in ring order.
	const ondrawn = vi.fn();
	const screen = await mount({ ondrawn, bufferM: 800 });

	await screen.getByRole('button', { name: /draw a box/i }).click();
	await expect.poll(() => state.finish).not.toBeNull();
	// Both modes are registered on the engine, so starting it is not enough — the
	// pressed button has to select one, or every draw is whatever mode is first.
	expect(state.modes).toEqual(['rectangle']);
	expect(state.started).toBe(1);

	state.snapshot = square;
	state.finish!('feature-1');

	expect(ondrawn).toHaveBeenCalledWith({
		kind: 'bounds',
		bbox: [7.6, 45.0, 7.7, 45.1],
		buffer_m: 800
	});
});

test('a finished outline stays GeoJSON', async () => {
	const ondrawn = vi.fn();
	const screen = await mount({ ondrawn });

	await screen.getByRole('button', { name: /draw an outline/i }).click();
	await expect.poll(() => state.finish).not.toBeNull();
	expect(state.modes).toEqual(['polygon']);

	state.snapshot = square;
	state.finish!('feature-1');

	expect(ondrawn.mock.calls[0][0]).toMatchObject({
		kind: 'geojson',
		geojson: { type: 'Polygon' }
	});
});

test('leaving draw mode tears the engine down', async () => {
	const screen = await mount();

	await screen.getByRole('button', { name: /draw a box/i }).click();
	await expect.poll(() => state.finish).not.toBeNull();
	await screen.getByRole('button', { name: /stop drawing/i }).click();

	await expect.poll(() => state.stopped).toBeGreaterThan(0);
});

test('switching tools re-selects the mode rather than stacking engines', async () => {
	const screen = await mount();

	await screen.getByRole('button', { name: /draw a box/i }).click();
	await expect.poll(() => state.started).toBe(1);
	await screen.getByRole('button', { name: /draw an outline/i }).click();

	// One engine torn down, one started, and the new mode actually selected.
	await expect.poll(() => state.modes).toEqual(['rectangle', 'polygon']);
	expect(state.stopped).toBe(1);
});

test('a basemap swap re-attaches the engine instead of leaving it dead', async () => {
	// The adapter registers no `style.load` listener of its own, so a theme flip
	// mid-draw wipes its layers and the tool goes on looking active.
	const map = fakeMap();
	const screen = await mount({ map });

	await screen.getByRole('button', { name: /draw a box/i }).click();
	await expect.poll(() => state.started).toBe(1);

	map.reloadStyle();

	await expect.poll(() => state.started).toBe(2);
	expect(state.stopped).toBe(1);
	expect(state.modes).toEqual(['rectangle', 'rectangle']);
});

test('the tools are inert until a map exists', async () => {
	const screen = await mount({ map: undefined });

	const button = screen.getByRole('button', { name: /draw a box/i });
	expect((button.element() as HTMLButtonElement).disabled).toBe(true);
});
