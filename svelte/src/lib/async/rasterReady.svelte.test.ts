import { flushSync } from 'svelte';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { RASTER_WAIT_MS, rasterReady } from './rasterReady.svelte.js';

let url = $state<string | null>(null);
let raster: ReturnType<typeof rasterReady>;
let stop: () => void;
const show = (next: string | null) => {
	url = next;
	flushSync();
	return raster.ready;
};

beforeEach(() => {
	vi.useFakeTimers();
	url = null;
	stop = $effect.root(() => {
		raster = rasterReady(() => url);
	});
	flushSync();
});
afterEach(() => {
	stop();
	vi.useRealTimers();
});

test('nothing to wait for is ready', () => {
	expect(raster.ready).toBe(true);
});

test('ready once its tiles are in, not another raster’s', () => {
	expect(show('a')).toBe(false);
	raster.tilesReady('b');
	expect(raster.ready).toBe(false);
	raster.tilesReady('a');
	expect(raster.ready).toBe(true);
});

test('ready after its time, tiles or not', () => {
	show('a');
	vi.advanceTimersByTime(RASTER_WAIT_MS - 1);
	expect(raster.ready).toBe(false);
	vi.advanceTimersByTime(1);
	expect(raster.ready).toBe(true);
});

test('waits anew at a new address, and at one it has shown before', () => {
	show('a');
	raster.tilesReady('a');
	expect(show('b')).toBe(false);
	// The time already spent on the last one does not count.
	vi.advanceTimersByTime(RASTER_WAIT_MS - 1);
	expect(show('a')).toBe(false);
	vi.advanceTimersByTime(1);
	expect(raster.ready).toBe(false);
});

test('tiles wait for the other parts of the frame only up to the existing deadline', () => {
	let complete = false;
	const dispose = $effect.root(() => {
		raster = rasterReady(
			() => url,
			() => complete
		);
	});
	show('a');
	raster.tilesReady('a');
	expect(raster.ready).toBe(false);
	complete = true;
	expect(raster.ready).toBe(true);
	complete = false;
	show('b');
	raster.tilesReady('b');
	vi.advanceTimersByTime(RASTER_WAIT_MS);
	expect(raster.ready).toBe(true);
	dispose();
});
