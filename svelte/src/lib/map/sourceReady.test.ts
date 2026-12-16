import type { Map as MlMap } from 'maplibre-gl';
import { describe, expect, it, vi } from 'vitest';
import { whenSourceReady } from './sourceReady';

/** The four events it listens to, fired by hand, and a source whose load
 *  state the test sets. */
function fakeMap() {
	const listeners = new Map<string, Set<(event: { sourceId?: string }) => void>>();
	const state = { exists: true, loaded: false };
	const map = {
		on: (type: string, listener: (event: { sourceId?: string }) => void) => {
			if (!listeners.has(type)) listeners.set(type, new Set());
			listeners.get(type)!.add(listener);
		},
		off: (type: string, listener: (event: { sourceId?: string }) => void) =>
			listeners.get(type)?.delete(listener),
		getSource: () => (state.exists ? {} : undefined),
		isSourceLoaded: () => state.loaded
	};
	const fire = (type: string, event: { sourceId?: string } = {}) =>
		[...(listeners.get(type) ?? [])].forEach((listener) => listener(event));
	const count = () => [...listeners.values()].reduce((sum, set) => sum + set.size, 0);
	return { map: map as unknown as MlMap, state, fire, count };
}

describe('whenSourceReady', () => {
	it('ignores a loaded report before the first render', () => {
		// MapLibre calls a source no render has seen yet "loaded".
		const { map, state, fire } = fakeMap();
		const ready = vi.fn();
		whenSourceReady(map, 'next', ready);
		state.loaded = true;
		fire('sourcedata', { sourceId: 'next' });
		fire('idle');
		expect(ready).not.toHaveBeenCalled();
		fire('render');
		expect(ready).toHaveBeenCalledTimes(1);
	});

	it('waits after the render until the source has its tiles', () => {
		const { map, state, fire, count } = fakeMap();
		const ready = vi.fn();
		whenSourceReady(map, 'next', ready);
		fire('render');
		fire('sourcedata', { sourceId: 'next' });
		expect(ready).not.toHaveBeenCalled();
		state.loaded = true;
		fire('sourcedata', { sourceId: 'shown' });
		expect(ready).not.toHaveBeenCalled();
		fire('error', { sourceId: 'next' });
		expect(ready).toHaveBeenCalledTimes(1);
		// Once only, and every listener is gone.
		fire('idle');
		expect(ready).toHaveBeenCalledTimes(1);
		expect(count()).toBe(0);
	});

	it('waits for a source that is not on the map yet', () => {
		const { map, state, fire } = fakeMap();
		const ready = vi.fn();
		state.exists = false;
		state.loaded = true;
		whenSourceReady(map, 'next', ready);
		fire('render');
		expect(ready).not.toHaveBeenCalled();
		state.exists = true;
		// MapLibre has not yet chosen the tiles in view of a source just added.
		fire('sourcedata', { sourceId: 'next' });
		expect(ready).not.toHaveBeenCalled();
		fire('render');
		expect(ready).toHaveBeenCalledTimes(1);
	});

	it('never reports once cancelled', () => {
		const { map, state, fire, count } = fakeMap();
		const ready = vi.fn();
		const cancel = whenSourceReady(map, 'next', ready);
		cancel();
		state.loaded = true;
		fire('render');
		expect(ready).not.toHaveBeenCalled();
		expect(count()).toBe(0);
	});
});
