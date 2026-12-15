import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { apiFetch } from '#lib/api/client.js';

import { rasterHit } from './rasterHover';
import type { RasterTileJson } from './valueRaster';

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
	beforeEach(() => {
		vi.stubGlobal('window', { location: { origin: 'http://ghsci.test' } });
		// No image decoder here: every decode fails, as a garbled tile's would.
		vi.stubGlobal('createImageBitmap', () => Promise.reject(new Error('not an image')));
	});
	afterEach(() => {
		fetchTile.mockReset();
		vi.unstubAllGlobals();
	});

	it('a tile that failed to arrive is asked for again, without waking a loop', async () => {
		const tj = tileJson('failed');
		const wake = vi.fn();
		fetchTile.mockRejectedValueOnce(new TypeError('network down'));
		expect(rasterHit(tj, HERE, wake)).toBeUndefined();
		await settle();
		expect(wake).not.toHaveBeenCalled();

		fetchTile.mockResolvedValueOnce(new Response(null, { status: 204 }));
		expect(rasterHit(tj, HERE, wake)).toBeUndefined();
		await settle();
		expect(fetchTile).toHaveBeenCalledTimes(2);
		expect(rasterHit(tj, HERE, wake)).toBeNull();
	});

	it('a server error is not kept either', async () => {
		const tj = tileJson('error');
		fetchTile.mockResolvedValueOnce(new Response(null, { status: 503 }));
		rasterHit(tj, HERE, () => {});
		await settle();
		fetchTile.mockResolvedValueOnce(new Response(null, { status: 204 }));
		rasterHit(tj, HERE, () => {});
		expect(fetchTile).toHaveBeenCalledTimes(2);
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
