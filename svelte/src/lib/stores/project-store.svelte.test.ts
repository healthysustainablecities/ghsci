import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// Control the draft PUT + GET so we can simulate transient failures and the
// draft/snapshot hydration paths.
const { put, get } = vi.hoisted(() => ({ put: vi.fn(), get: vi.fn() }));
vi.mock('$lib/api/client', () => ({
	api: { PUT: put, GET: get, POST: vi.fn() }
}));

import { flushSync } from 'svelte';
import { projectStore, ProjectStore } from './project.svelte';

describe('ProjectStore autosave resilience', () => {
	beforeEach(() => {
		localStorage.clear();
		put.mockReset();
		get.mockReset();
		vi.useFakeTimers();
	});
	afterEach(() => {
		vi.useRealTimers();
	});

	it('retries a transient save failure (network / 5xx) until it succeeds', async () => {
		put
			.mockResolvedValueOnce({ error: { detail: 'boom' }, response: { status: 503 } })
			.mockResolvedValueOnce({ error: undefined, response: { status: 200 } });

		await projectStore.create('Retry Test'); // create → immediate save → first PUT fails
		expect(put).toHaveBeenCalledTimes(1);
		expect(projectStore.syncStatus).toBe('error');

		await vi.advanceTimersByTimeAsync(2000); // backoff elapses → retry succeeds
		expect(put).toHaveBeenCalledTimes(2);
		expect(projectStore.syncStatus).toBe('synced');
	});

	it('does NOT retry a 4xx — the draft is rejected; the next edit re-attempts', async () => {
		put.mockResolvedValue({ error: { detail: 'bad' }, response: { status: 422 } });

		await projectStore.create('Bad Draft');
		expect(put).toHaveBeenCalledTimes(1);
		expect(projectStore.syncStatus).toBe('error');

		await vi.advanceTimersByTimeAsync(60_000); // well past any backoff window
		expect(put).toHaveBeenCalledTimes(1); // never retried
	});

	it('createExample seeds a complete, apply-ready Las Palmas config and persists it', async () => {
		put.mockResolvedValue({ error: undefined, response: { status: 200 } });

		await projectStore.createExample();
		expect(put).toHaveBeenCalledTimes(1);
		expect(projectStore.syncStatus).toBe('synced');
		expect(projectStore.config.codename).toBe('las-palmas-example');
		// The whole point of the example: a real region, so it validates out of the box.
		expect(projectStore.config.region.bbox).toBeDefined();
	});

	// Regression: opening a project that was created via apply/API (a snapshot but
	// NO draft — e.g. the bundled Las Palmas) must hydrate its REAL config from the
	// latest snapshot, not blank `defaultConfig()` ("Untitled project"), and persist
	// a draft so it survives reload.
	it('open() hydrates a snapshot-only project from its latest snapshot, not blank defaults', async () => {
		const realConfig = {
			name: 'Las Palmas de Gran Canaria',
			codename: 'las-palmas',
			target_year: 2026,
			country: { code: 'ES' },
			metric_crs: { id: 'EPSG:5635' },
			region: { kind: 'file', path: '/data/lp.gpkg' },
			sources: { population: { loader: 'raster_grid_loader', preset: 'ghs_pop_2023a', params: {} } }
		};
		get.mockImplementation((path: string) => {
			if (path.endsWith('/draft'))
				return Promise.resolve({
					data: undefined,
					error: { detail: 'none' },
					response: { status: 404 }
				});
			if (path.endsWith('/snapshots'))
				return Promise.resolve({
					data: { items: [{ id: 'snap-1' }] },
					error: undefined,
					response: { status: 200 }
				});
			if (path.includes('/snapshots/'))
				return Promise.resolve({
					data: { config_json: JSON.stringify(realConfig) },
					error: undefined,
					response: { status: 200 }
				});
			return Promise.resolve({
				data: undefined,
				error: { detail: 'x' },
				response: { status: 500 }
			});
		});
		put.mockResolvedValue({ error: undefined, response: { status: 200 } });

		await projectStore.open('9d34e971-f1e4-4c13-87e6-e2daa462947a', {
			name: 'Las Palmas de Gran Canaria',
			codename: 'las-palmas'
		});

		expect(projectStore.config.name).toBe('Las Palmas de Gran Canaria');
		expect(projectStore.config.codename).toBe('las-palmas');
		expect(projectStore.config.region.kind).toBe('file');
		// Missing typed sections fall back to defaults (merged over the snapshot).
		expect(projectStore.config.street_network?.profile).toBe('walking');
		expect(put).toHaveBeenCalled(); // persisted a draft → reload stays on the project
	});

	// When a draftless project has no snapshot either, fall back to identity +
	// defaults (so the name is still right), not a generic "Untitled project".
	it('open() falls back to identity defaults when there is neither draft nor snapshot', async () => {
		get.mockImplementation((path: string) => {
			if (path.endsWith('/draft'))
				return Promise.resolve({
					data: undefined,
					error: { detail: 'none' },
					response: { status: 404 }
				});
			if (path.endsWith('/snapshots'))
				return Promise.resolve({
					data: { items: [] },
					error: undefined,
					response: { status: 200 }
				});
			return Promise.resolve({
				data: undefined,
				error: { detail: 'x' },
				response: { status: 500 }
			});
		});
		put.mockResolvedValue({ error: undefined, response: { status: 200 } });

		await projectStore.open('11111111-1111-1111-1111-111111111111', {
			name: 'Fresh City',
			codename: 'fresh-city'
		});

		expect(projectStore.config.name).toBe('Fresh City');
		expect(projectStore.config.codename).toBe('fresh-city');
		expect(put).toHaveBeenCalled();
	});

	const complete = {
		name: 'Las Palmas (apply demo)',
		codename: 'las-palmas-apply-demo',
		region: { kind: 'bounds', bbox: [-15.47, 28.06, -15.33, 28.18] },
		sources: {
			population: {
				loader: 'raster_grid_loader',
				preset: 'ghs_pop_2023a',
				params: { source_path: '/data/lp.tif' }
			}
		}
	};

	function deferred<T>() {
		let resolve!: (v: T) => void;
		const promise = new Promise<T>((r) => (resolve = r));
		return { promise, resolve };
	}

	/** Map recorded PUT calls to the `name` of each persisted draft body. */
	function putBodyNames(): (string | undefined)[] {
		return put.mock.calls.map((c: unknown[]) => (c[1] as { body: { name?: string } }).body.name);
	}

	// Regression: resuming a project on load (constructor reads the localStorage
	// pointer and hydrates the backend draft) must NEVER autosave the seeded
	// default ("Untitled project") over a complete backend draft. The blank
	// default config is what `new ProjectStore()` starts with before the draft
	// fetch resolves; autosave must stay suppressed until it does.
	it('resume from a pointer never autosaves defaults over a complete backend draft', async () => {
		get.mockImplementation((path: string) =>
			path.endsWith('/draft')
				? Promise.resolve({ data: complete, error: undefined, response: { status: 200 } })
				: Promise.resolve({ data: undefined, error: { detail: 'x' }, response: { status: 500 } })
		);
		put.mockResolvedValue({ error: undefined, response: { status: 200 } });
		localStorage.setItem('ghsci_current_project_id', 'resume-1');

		const store = new ProjectStore();
		flushSync(); // autosave effect's first pass (config is still the blank default)
		await vi.advanceTimersByTimeAsync(0); // hydrate() resolves and applies the draft
		flushSync();
		await vi.advanceTimersByTimeAsync(SAVE_DEBOUNCE_MS_TEST + 100); // any debounced save would fire

		expect(putBodyNames()).not.toContain('Untitled project');
		expect(store.config.region.bbox).toEqual([-15.47, 28.06, -15.33, 28.18]);
		expect(store.config.sources.population.params.source_path).toBe('/data/lp.tif');
	});

	// Regression for the underlying race: a debounced save queued while the draft
	// is still loading (a transient local mutation before the draft arrives) must
	// not survive hydration. Its stale timer would otherwise fire AFTER hydrate
	// swapped the draft in, silently clobbering the loaded draft with stale state.
	it('a save queued during a slow hydrate does not clobber the loaded draft', async () => {
		const d = deferred<unknown>();
		get.mockImplementation((path: string) =>
			path.endsWith('/draft')
				? d.promise
				: Promise.resolve({ data: undefined, error: { detail: 'x' }, response: { status: 500 } })
		);
		put.mockResolvedValue({ error: undefined, response: { status: 200 } });
		localStorage.setItem('ghsci_current_project_id', 'slow-hydrate-1');
		const store = new ProjectStore();
		flushSync(); // effect's first pass: config === lastSaved → no save

		// Local config changes while the backend draft is still in flight.
		store.config.name = 'Local-while-loading';
		flushSync();

		// The authoritative backend draft arrives and is applied.
		d.resolve({ data: complete, error: undefined, response: { status: 200 } });
		await vi.advanceTimersByTimeAsync(0);
		flushSync();
		// Any stale debounce timer would fire here, AFTER hydrate.
		await vi.advanceTimersByTimeAsync(SAVE_DEBOUNCE_MS_TEST + 100);
		flushSync();

		expect(putBodyNames()).not.toContain('Local-while-loading');
		expect(store.config.name).toBe('Las Palmas (apply demo)');
		expect(store.config.region.bbox).toEqual([-15.47, 28.06, -15.33, 28.18]);
	});

	// `close()` is the public "leave the current project" entry point used after
	// the open project is deleted — it must drop back to a blank selector state.
	it('close() clears id, config, and the resume pointer', async () => {
		put.mockResolvedValue({ error: undefined, response: { status: 200 } });
		await projectStore.create('Doomed Project');
		expect(projectStore.id).not.toBe('');
		expect(localStorage.getItem('ghsci_current_project_id')).toBe(projectStore.id);

		projectStore.close();

		expect(projectStore.id).toBe('');
		expect(projectStore.config.name).toBe('Untitled project');
		expect(localStorage.getItem('ghsci_current_project_id')).toBeNull();
		expect(localStorage.getItem('ghsci_current_project')).toBeNull();
	});
});

const SAVE_DEBOUNCE_MS_TEST = 1000;
