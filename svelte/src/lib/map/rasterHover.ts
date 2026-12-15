// The value under the pointer on a value raster (ADR 0027): the code at the cell's
// centre in the `maxzoom` tile, where a pixel is at most a quarter of a cell. The
// tile is fetched and decoded once and kept in a small cache, so the read is
// synchronous, as the hover controller's hit-test is: a read whose tile is not in
// yet answers `undefined` (not ready) and calls `wake` once it is.
import { apiFetch } from '#lib/api/client.js';

import { cellAt, type RasterTileJson, tilePixel, valueOf } from './valueRaster';

const TILE_CACHE = 16;
// A tile request that hangs is given up after this; one that failed is no value
// until RETRY_MS later, then asked for again.
const FETCH_TIMEOUT_MS = 10_000;
const RETRY_MS = 5_000;

// `retryAt`: the time a failed tile is asked for again.
type Tile = { data?: Uint8ClampedArray | null; waiting: Set<() => void>; retryAt?: number };
const tiles = new Map<string, Tile>();

/** The tile's pixels; `null` for an empty tile (204) or one that cannot be decoded.
 *  Rejects when the tile did not arrive: that is not an answer to keep. */
async function decode(url: string): Promise<Uint8ClampedArray | null> {
	const response = await apiFetch(url, { signal: AbortSignal.timeout(FETCH_TIMEOUT_MS) });
	if (response.status === 204) return null;
	if (!response.ok) throw new Error(`raster tile ${url}: ${response.status}`);
	try {
		const bitmap = await createImageBitmap(await response.blob(), {
			colorSpaceConversion: 'none',
			premultiplyAlpha: 'none'
		});
		const context = new OffscreenCanvas(bitmap.width, bitmap.height).getContext('2d')!;
		context.drawImage(bitmap, 0, 0);
		return context.getImageData(0, 0, bitmap.width, bitmap.height).data;
	} catch {
		return null;
	}
}

function tile(url: string, wake: () => void): Tile {
	const cached = tiles.get(url);
	if (cached?.retryAt !== undefined && Date.now() >= cached.retryAt) tiles.delete(url);
	else if (cached) {
		// Most recently used last: the first key is the one to drop.
		tiles.delete(url);
		tiles.set(url, cached);
		if (cached.data === undefined) cached.waiting.add(wake);
		return cached;
	}
	const fresh: Tile = { waiting: new Set([wake]) };
	tiles.set(url, fresh);
	if (tiles.size > TILE_CACHE) tiles.delete(tiles.keys().next().value!);
	// A tile that cannot be decoded reads as no value. One that did not arrive, or
	// hung, reads as no value too, so the read held for it is answered, until a
	// read after `retryAt` asks again: waking into a new request at once would loop
	// while the server is down.
	const settle = (data: Uint8ClampedArray | null) => {
		fresh.data = data;
		for (const waiter of fresh.waiting) waiter();
		fresh.waiting.clear();
	};
	void decode(url).then(settle, () => {
		fresh.retryAt = Date.now() + RETRY_MS;
		settle(null);
	});
	return fresh;
}

/** The cell under `lngLat` and its value; `null` off the lattice or on a cell with
 *  no value; `undefined` while its tile is still coming (then `wake` is called). */
export function rasterHit(
	tj: RasterTileJson,
	lngLat: [number, number],
	wake: () => void
):
	| { row: number; col: number; ring: [number, number][]; code: number; value: number }
	| null
	| undefined {
	const cell = cellAt(lngLat, tj);
	if (!cell) return null;
	const { x, y, px, py } = tilePixel(cell.centre, tj.maxzoom, tj.tileSize);
	const template = tj.tiles[0]
		.replace('{z}', String(tj.maxzoom))
		.replace('{x}', String(x))
		.replace('{y}', String(y));
	const data = tile(window.location.origin + template, wake).data;
	if (!data) return data;
	const at = (py * tj.tileSize + px) * 4;
	const code = data[at] * 65536 + data[at + 1] * 256 + data[at + 2];
	const value = valueOf(code, tj);
	return value === null ? null : { row: cell.row, col: cell.col, ring: cell.ring, code, value };
}
