import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { latestOnly, thresholdPaintAllowed } from './accessView';

describe('thresholdPaintAllowed', () => {
	it('only at or above the exact zoom', () => {
		expect(thresholdPaintAllowed(10.99, 11)).toBe(false);
		expect(thresholdPaintAllowed(11, 11)).toBe(true);
		expect(thresholdPaintAllowed(13.5, 11)).toBe(true);
	});
});

describe('latestOnly', () => {
	beforeEach(() => vi.useFakeTimers());
	afterEach(() => vi.useRealTimers());

	it('debounces 250 ms: a burst of changes is one request, for the last', async () => {
		const fetch = vi.fn((p: number) => Promise.resolve(p));
		const seen: unknown[] = [];
		const loader = latestOnly(fetch, (r) => seen.push(r));
		loader.request(100);
		loader.request(150);
		await vi.advanceTimersByTimeAsync(249);
		loader.request(200);
		await vi.advanceTimersByTimeAsync(249);
		expect(fetch).not.toHaveBeenCalled();
		await vi.advanceTimersByTimeAsync(1);
		expect(fetch).toHaveBeenCalledTimes(1);
		expect(fetch.mock.calls[0][0]).toBe(200);
		expect(seen).toEqual([{ ok: 200 }]);
	});

	it('a stale response never overwrites a newer one, and its request is aborted', async () => {
		const pending: { p: number; signal: AbortSignal; resolve: (v: number) => void }[] = [];
		const fetch = (p: number, signal: AbortSignal) =>
			new Promise<number>((resolve) => pending.push({ p, signal, resolve }));
		const seen: unknown[] = [];
		const loader = latestOnly(fetch, (r) => seen.push(r));
		loader.request(100);
		await vi.advanceTimersByTimeAsync(250);
		loader.request(200);
		expect(pending[0].signal.aborted).toBe(true);
		await vi.advanceTimersByTimeAsync(250);
		pending[1].resolve(200);
		await vi.advanceTimersByTimeAsync(0);
		pending[0].resolve(100); // the old answer arrives late
		await vi.advanceTimersByTimeAsync(0);
		expect(seen).toEqual([{ ok: 200 }]);
	});

	it('an error of the latest request is reported; one of a superseded one is not', async () => {
		let reject: (e: unknown) => void = () => {};
		const fetch = vi.fn((_p: number) => new Promise<number>((_resolve, rej) => (reject = rej)));
		const seen: unknown[] = [];
		const loader = latestOnly(fetch, (r) => seen.push(r));
		loader.request(1);
		await vi.advanceTimersByTimeAsync(250);
		const first = reject;
		loader.request(2);
		first(new Error('aborted'));
		await vi.advanceTimersByTimeAsync(250);
		reject(new Error('boom'));
		await vi.advanceTimersByTimeAsync(0);
		expect(seen).toEqual([{ error: new Error('boom') }]);
	});

	it('dispose cancels what is pending', async () => {
		const fetch = vi.fn((p: number) => Promise.resolve(p));
		const loader = latestOnly(fetch, () => {});
		loader.request(1);
		loader.dispose();
		await vi.advanceTimersByTimeAsync(500);
		expect(fetch).not.toHaveBeenCalled();
	});
});
