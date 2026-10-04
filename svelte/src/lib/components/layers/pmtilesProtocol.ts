import { addProtocol, type AddProtocolAction } from 'maplibre-gl';
import { Protocol } from 'pmtiles';

let registered = false;

/** Register PMTiles once for both MapLibre's main thread and map workers. */
export function ensurePmtilesProtocol(): void {
	if (registered) return;
	const protocol = new Protocol();
	addProtocol('pmtiles', sharedTileRequests(protocol.tile));
	registered = true;
}

type Response = Awaited<ReturnType<AddProtocolAction>>;
type Shared = { response: Promise<Response>; controller: AbortController; waiting: number };

/**
 * One fetch for identical requests in flight at the same time.
 *
 * The results surface and the input grid read the same archive through sources
 * of their own: one shared source would re-lay out both on every metric switch
 * (reports/RESULTS_MAP_SOURCES_BENCH_2026-10-02.md). So both ask for the same
 * tile in the same frame, which doubles the bytes, and in Chrome the second of
 * two concurrent requests for one range can come back truncated: the tile errors
 * and stays blank while it is in view.
 *
 * The shared fetch is aborted only once every caller has given up, and each
 * caller gets its own copy of the bytes, since MapLibre transfers them to a
 * worker. Only requests in flight together are joined; nothing is cached.
 */
export function sharedTileRequests(load: AddProtocolAction): AddProtocolAction {
	const inFlight = new Map<string, Shared>();
	return (params, caller) => {
		let shared = inFlight.get(params.url);
		if (!shared) {
			const controller = new AbortController();
			const entry: Shared = {
				controller,
				waiting: 0,
				response: load(params, controller).finally(() => {
					if (inFlight.get(params.url) === entry) inFlight.delete(params.url);
				})
			};
			inFlight.set(params.url, entry);
			shared = entry;
		}
		const entry = shared;
		entry.waiting += 1;
		return new Promise<Response>((resolve, reject) => {
			const giveUp = () => {
				entry.waiting -= 1;
				if (entry.waiting === 0) {
					// Out of the map first: a request arriving now must not join a fetch
					// that is already aborted.
					if (inFlight.get(params.url) === entry) inFlight.delete(params.url);
					entry.controller.abort();
				}
				reject(caller.signal.reason);
			};
			caller.signal.addEventListener('abort', giveUp, { once: true });
			entry.response.then(
				(response) => {
					caller.signal.removeEventListener('abort', giveUp);
					const data = response.data;
					resolve({ ...response, data: data instanceof Uint8Array ? data.slice() : data });
				},
				(error) => {
					caller.signal.removeEventListener('abort', giveUp);
					reject(error);
				}
			);
		});
	};
}
