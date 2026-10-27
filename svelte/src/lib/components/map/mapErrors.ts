// What to do with a MapLibre `error` event, decided from its structure, never
// from its message text. MapLibre 6 errors carry that structure: an AJAXError
// has the response `status` and the request `url`, an error from a source
// carries that source's `sourceId`, and a failed WebGL start is a
// GPUInitializationError with neither.
//
// Two cases never arrive here: MapLibre swallows a 404 tile (an empty tile is
// normal), and style-spec notices from a third-party basemap reach only
// console.warn.

type MapErrorAction =
	/** An aborted request: superseded, not failed. */
	| { kind: 'ignore' }
	/** Worth a warning: the request may succeed if asked again. */
	| { kind: 'transient' }
	/** The basemap's style, sprite, glyphs or tiles. The app's data still draws. */
	| { kind: 'basemap' }
	/** The app refused the session: the API client's 401 policy applies. */
	| { kind: 'unauthorized'; url: string }
	/** The app's own data for one source: that layer is blank. */
	| { kind: 'layer'; sourceId: string }
	/** Anything else, including a map that cannot draw at all. */
	| { kind: 'fatal' };

type MapErrorEvent = { error?: unknown; sourceId?: string };

// 409: the server cannot serve it YET — an indicator tile before the grid's block
// pyramid is built. The results map retries its own tiles (ResultsMapImplementation).
function isTransient(status: number): boolean {
	return status === 0 || status === 408 || status === 409 || status === 429 || status >= 500;
}

export function classifyMapError(event: MapErrorEvent, basemapOrigin: string): MapErrorAction {
	const error = (event.error ?? {}) as { name?: unknown; status?: unknown; url?: unknown };
	if (error.name === 'AbortError') return { kind: 'ignore' };
	if (typeof error.status === 'number' && isTransient(error.status)) return { kind: 'transient' };
	if (typeof error.url === 'string' && URL.canParse(error.url)) {
		if (new URL(error.url).origin === basemapOrigin) return { kind: 'basemap' };
		if (error.status === 401) return { kind: 'unauthorized', url: error.url };
	}
	if (event.sourceId) return { kind: 'layer', sourceId: event.sourceId };
	return { kind: 'fatal' };
}
