// Pure localStorage I/O for the project store — extracted from ProjectStore so
// the reactive class stays a thin coordinator.
//
// SEMANTICS: localStorage is a CACHE + a resume pointer, never the source of
// truth (the backend draft is). So every write is best-effort and MUST NOT
// throw: a full/blocked/absent store can never be allowed to break the app or
// abort a create/adopt before the backend save runs (which would leave a dead
// pointer to a project that was never persisted → 404s on open). Reads swallow
// parse errors and return null. SSR-safe: callers gate on `typeof window`.

const ID_KEY = 'ghsci_current_project_id';
const CACHE_KEY = 'ghsci_current_project';

/** The resume pointer (current project id), or null when none is remembered. */
export function readPointer(): string | null {
	return localStorage.getItem(ID_KEY);
}

/** Best-effort write of the resume pointer. MUST NOT throw: the backend draft is
 *  the source of truth, so a full/blocked localStorage can't be allowed to abort
 *  create/adopt before the backend save runs (which would leave a dead pointer to
 *  a project that was never persisted → 404s on open). */
export function writePointer(id: string): void {
	try {
		localStorage.setItem(ID_KEY, id);
	} catch (e) {
		console.warn('LocalStorage quota exceeded; resume pointer not saved.', e);
	}
}

/** The raw cached config JSON, or null when absent. */
export function readCachedConfig(): string | null {
	return localStorage.getItem(CACHE_KEY);
}

/** Best-effort write of the latest local state to the offline cache. */
export function writeCachedConfig(json: string): void {
	try {
		localStorage.setItem(CACHE_KEY, json);
	} catch (e) {
		console.warn('LocalStorage quota exceeded; saving to backend only.', e);
	}
}

/** Drop the resume pointer + offline cache (project switch / forget). */
export function clearPersistence(): void {
	try {
		localStorage.removeItem(ID_KEY);
		localStorage.removeItem(CACHE_KEY);
	} catch {
		/* best-effort */
	}
}
