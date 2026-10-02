import type { AddProtocolAction, RequestParameters } from 'maplibre-gl';
import { describe, expect, it, vi } from 'vitest';
import { sharedTileRequests } from './pmtilesProtocol';

const TILE = { url: 'pmtiles://http://x/grid_cell.pmtiles/12/2140/1460' } as RequestParameters;

/** A tile load that waits for `release`, and rejects if its own signal aborts. */
function heldLoad() {
	let release = (_data: Uint8Array) => {};
	const load = vi.fn<AddProtocolAction>(
		(_params, controller) =>
			new Promise((resolve, reject) => {
				release = (data) => resolve({ data });
				controller.signal.addEventListener('abort', () => reject(controller.signal.reason));
			})
	);
	return { load, release: (data: Uint8Array) => release(data) };
}

describe('sharedTileRequests', () => {
	it('fetches a tile once for two requests in flight together, a copy each', async () => {
		const bytes = new Uint8Array([1, 2, 3]);
		const load = vi.fn<AddProtocolAction>(async () => ({ data: bytes }));
		const request = sharedTileRequests(load);

		const [a, b] = await Promise.all([
			request(TILE, new AbortController()),
			request(TILE, new AbortController())
		]);
		expect(load).toHaveBeenCalledTimes(1);
		expect(a.data).toEqual(bytes);
		expect(b.data).toEqual(bytes);
		// MapLibre transfers each buffer to a worker, which detaches it.
		expect((a.data as Uint8Array).buffer).not.toBe((b.data as Uint8Array).buffer);
	});

	it('keeps the fetch alive for the caller still waiting when another gives up', async () => {
		const { load, release } = heldLoad();
		const request = sharedTileRequests(load);
		const leaving = new AbortController();
		const left = request(TILE, leaving);
		const staying = request(TILE, new AbortController());

		leaving.abort();
		await expect(left).rejects.toMatchObject({ name: 'AbortError' });
		expect(load.mock.calls[0][1].signal.aborted).toBe(false);
		release(new Uint8Array([7]));
		await expect(staying).resolves.toMatchObject({ data: new Uint8Array([7]) });
	});

	it('aborts the fetch once every caller has given up, and a new request fetches anew', async () => {
		const { load } = heldLoad();
		const request = sharedTileRequests(load);
		const first = new AbortController();
		const second = new AbortController();
		const results = [request(TILE, first), request(TILE, second)];

		first.abort();
		second.abort();
		// At once, before the aborted fetch has even settled.
		const later = new AbortController();
		const next = request(TILE, later);
		expect(load.mock.calls[0][1].signal.aborted).toBe(true);
		expect(load).toHaveBeenCalledTimes(2);
		expect(load.mock.calls[1][1].signal.aborted).toBe(false);
		later.abort();
		await Promise.allSettled([...results, next]);
	});

	it('caches nothing: a request after the first has settled fetches again', async () => {
		const load = vi.fn<AddProtocolAction>(async () => ({ data: new Uint8Array([1]) }));
		const request = sharedTileRequests(load);
		await request(TILE, new AbortController());
		await request(TILE, new AbortController());
		expect(load).toHaveBeenCalledTimes(2);
	});
});
