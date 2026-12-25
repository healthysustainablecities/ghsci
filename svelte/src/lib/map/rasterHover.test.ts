import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';

import { apiFetch } from '#lib/api/client.js';

import { rasterHit } from './rasterHover';
import { loadProjection, type RasterTileJson } from './valueRaster';

vi.mock('#lib/api/client.js', () => ({ apiFetch: vi.fn() }));
const fetchTile = vi.mocked(apiFetch);

// One lattice per test, each on its own tile address: the tile cache is the module's.
const tileJson = (key: string): RasterTileJson => ({
	vmin: 0,
	step: 1,
	rule: 'mean',
	crs: '+proj=longlat +datum=WGS84 +no_defs',
	transform: [0.01, 0, 10, 0, -0.01, 50],
	width: 100,
	height: 100,
	bounds: [10, 49, 11, 50],
	exact_zoom: 10,
	minzoom: 0,
	maxzoom: 12,
	percentiles: [],
	tilejson: '3.0.0',
	tiles: [`/api/v1/projects/p/rasters/${key}/{z}/{x}/{y}.png`],
	tileSize: 256
});
const HERE: [number, number] = [10.5, 49.5];
const settle = () => new Promise((done) => setTimeout(done, 0));

describe('rasterHit', () => {
	beforeAll(loadProjection);
	beforeEach(() => {
		vi.stubGlobal('window', { location: { origin: 'http://ghsci.test' } });
		// No image decoder here: every decode fails, as a garbled tile's would.
		vi.stubGlobal('createImageBitmap', () => Promise.reject(new Error('not an image')));
	});
	afterEach(() => {
		fetchTile.mockReset();
		vi.unstubAllGlobals();
		vi.useRealTimers();
	});

	it('a tile that did not arrive is unavailable, never no value, until it is asked for again', async () => {
		vi.useFakeTimers({ toFake: ['Date'] });
		const tj = tileJson('failed');
		for (const failure of [
			() => fetchTile.mockRejectedValueOnce(new TypeError('network')),
			() => fetchTile.mockResolvedValueOnce(new Response(null, { status: 503 }))
		]) {
			fetchTile.mockReset();
			const wake = vi.fn();
			failure();
			expect(rasterHit(tj, HERE, wake)).toBeUndefined();
			await settle();
			// The read that waited is answered once, and asking again is no request.
			expect(wake).toHaveBeenCalledTimes(1);
			const retryAt = Date.now() + 5_000;
			expect(rasterHit(tj, HERE, wake)).toEqual({ retryAt });
			vi.setSystemTime(retryAt - 1);
			expect(rasterHit(tj, HERE, wake)).toEqual({ retryAt });
			expect(fetchTile).toHaveBeenCalledTimes(1);
			expect(wake).toHaveBeenCalledTimes(1);
			vi.setSystemTime(retryAt);
		}
		fetchTile.mockResolvedValueOnce(new Response(null, { status: 204 }));
		expect(rasterHit(tj, HERE, () => {})).toBeUndefined();
		await settle();
		expect(rasterHit(tj, HERE, () => {})).toBeNull();
	});

	it('a tile that hangs, before its answer or in its body, is given up at the timeout', async () => {
		// The platform's own timeout signal, on a clock the test turns.
		vi.useFakeTimers({ toFake: ['setTimeout', 'Date'] });
		const timeout = vi.spyOn(AbortSignal, 'timeout').mockImplementation((ms) => {
			const controller = new AbortController();
			setTimeout(() => controller.abort(new DOMException('timed out', 'TimeoutError')), ms);
			return controller.signal;
		});
		const until = (signal: AbortSignal) =>
			new Promise<never>((_, reject) =>
				signal.addEventListener('abort', () => reject(signal.reason))
			);
		for (const [key, hang] of [
			['hung', (signal: AbortSignal) => until(signal)],
			[
				'hung-body',
				async (signal: AbortSignal) =>
					({ status: 200, ok: true, blob: () => until(signal) }) as unknown as Response
			]
		] as const) {
			const tj = tileJson(key);
			const wake = vi.fn();
			fetchTile.mockImplementationOnce((_url, init) => hang(init!.signal!));
			expect(rasterHit(tj, HERE, wake)).toBeUndefined();
			await vi.advanceTimersByTimeAsync(9_999);
			expect(wake).not.toHaveBeenCalled();
			expect(rasterHit(tj, HERE, () => {})).toBeUndefined();
			await vi.advanceTimersByTimeAsync(1);
			expect(wake).toHaveBeenCalledTimes(1);
			expect(rasterHit(tj, HERE, wake)).toEqual({ retryAt: Date.now() + 5_000 });
		}
		timeout.mockRestore();
	});

	it('an empty tile and one that cannot be decoded are kept: no value there', async () => {
		for (const [key, response] of [
			['empty', new Response(null, { status: 204 })],
			['garbled', new Response(new Blob(['not a png'], { type: 'image/png' }))]
		] as const) {
			fetchTile.mockReset();
			const tj = tileJson(key);
			const wake = vi.fn();
			fetchTile.mockResolvedValueOnce(response);
			rasterHit(tj, HERE, wake);
			await vi.waitFor(() => expect(wake).toHaveBeenCalled());
			expect(rasterHit(tj, HERE, wake)).toBeNull();
			expect(fetchTile).toHaveBeenCalledTimes(1);
		}
	});
});
