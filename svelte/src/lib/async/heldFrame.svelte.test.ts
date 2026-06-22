import { describe, expect, it } from 'vitest';
import { HeldFrame } from './heldFrame.svelte';

// Synchronous, like mapCamera.svelte.test.ts: the controller is imperative (sync()),
// so no $effect/flushSync is needed — drive it directly and assert the held frame.
describe('HeldFrame', () => {
	it('commits the first ready frame', () => {
		const hf = new HeldFrame<string, string>();
		hf.sync('a', true, () => 'A');
		expect(hf.current).toBe('A');
		expect(hf.isLoading).toBe(false);
		expect(hf.isStale).toBe(false);
	});

	it('holds the previous frame until the next is ready, then swaps atomically', () => {
		const hf = new HeldFrame<string, string>();
		hf.sync('a', true, () => 'A');

		// switch to 'b' before it's ready → keep showing A, but flag loading + stale
		hf.sync('b', false, () => 'B');
		expect(hf.current).toBe('A');
		expect(hf.isLoading).toBe(true);
		expect(hf.isStale).toBe(true);

		// 'b' becomes ready → swap to B in one step
		hf.sync('b', true, () => 'B');
		expect(hf.current).toBe('B');
		expect(hf.isLoading).toBe(false);
		expect(hf.isStale).toBe(false);
	});

	it('first load is loading but NOT stale (no previous frame to keep)', () => {
		const hf = new HeldFrame<string, string>();
		hf.sync('a', false, () => 'A');
		expect(hf.current).toBe(null);
		expect(hf.isLoading).toBe(true);
		expect(hf.isStale).toBe(false);
	});

	it('builds at most once per key (idempotent commit)', () => {
		const hf = new HeldFrame<string, number>();
		let builds = 0;
		hf.sync('a', true, () => ++builds);
		hf.sync('a', true, () => ++builds); // same key, already committed → no rebuild
		expect(hf.current).toBe(1);
		expect(builds).toBe(1);
	});

	it('reset() drops the held frame and target', () => {
		const hf = new HeldFrame<string, string>();
		hf.sync('a', true, () => 'A');
		hf.reset();
		expect(hf.current).toBe(null);
		expect(hf.isLoading).toBe(false);
		// a fresh, not-yet-ready selection reads as loading again
		hf.sync('b', false, () => 'B');
		expect(hf.isLoading).toBe(true);
	});
});
