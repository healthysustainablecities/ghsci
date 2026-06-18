import { describe, expect, it, vi } from 'vitest';
import type { Map as MlMap } from 'maplibre-gl';
import { MapCamera } from './mapCamera.svelte';

function fakeMap() {
	const idle: Array<() => void> = [];
	const fitBounds = vi.fn();
	const map = {
		fitBounds,
		once: (ev: string, cb: () => void) => {
			if (ev === 'idle') idle.push(cb);
		}
	} as unknown as MlMap;
	return { map, fitBounds, settle: () => idle.splice(0).forEach((cb) => cb()) };
}

describe('MapCamera', () => {
	it('fits exactly once per key, then re-fits when the key changes', () => {
		const { map, fitBounds } = fakeMap();
		const cam = new MapCamera();

		cam.sync(map, [1, 2, 3, 4], 'proj-a');
		cam.sync(map, [1, 2, 3, 4], 'proj-a'); // same key + bounds → no re-fit
		expect(fitBounds).toHaveBeenCalledTimes(1);

		cam.sync(map, [5, 6, 7, 8], 'proj-b'); // new key → re-fit
		expect(fitBounds).toHaveBeenCalledTimes(2);
	});

	it('reveals only once the map settles after the first fit', () => {
		const { map, settle } = fakeMap();
		const cam = new MapCamera();

		cam.sync(map, [1, 2, 3, 4], 'proj-a');
		expect(cam.revealed).toBe(false); // fit issued, not yet settled
		settle();
		expect(cam.revealed).toBe(true);
	});

	it('waits (no reveal) while loading with no bounds', () => {
		const { map, fitBounds } = fakeMap();
		const cam = new MapCamera();

		cam.sync(map, null, 'proj-a', { loading: true });
		expect(fitBounds).not.toHaveBeenCalled();
		expect(cam.revealed).toBe(false);
	});

	it('reveals a bounds-less map once loading finishes (no hang)', () => {
		const { map, fitBounds } = fakeMap();
		const cam = new MapCamera();

		cam.sync(map, null, 'proj-a', { loading: false });
		expect(fitBounds).not.toHaveBeenCalled();
		expect(cam.revealed).toBe(true);
	});

	it('does nothing without a map', () => {
		const cam = new MapCamera();
		cam.sync(undefined, [1, 2, 3, 4], 'proj-a');
		expect(cam.revealed).toBe(false);
	});
});
