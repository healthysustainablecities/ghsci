import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// Control the draft PUT + GET so we can simulate transient failures and the
// draft/snapshot hydration paths.
const { put, get } = vi.hoisted(() => ({ put: vi.fn(), get: vi.fn() }));
vi.mock('$lib/api/client', () => ({
	api: { PUT: put, GET: get, POST: vi.fn() }
}));

import { projectStore } from './project.svelte';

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
				return Promise.resolve({ data: undefined, error: { detail: 'none' }, response: { status: 404 } });
			if (path.endsWith('/snapshots'))
				return Promise.resolve({ data: { items: [{ id: 'snap-1' }] }, error: undefined, response: { status: 200 } });
			if (path.includes('/snapshots/'))
				return Promise.resolve({ data: { config_json: JSON.stringify(realConfig) }, error: undefined, response: { status: 200 } });
			return Promise.resolve({ data: undefined, error: { detail: 'x' }, response: { status: 500 } });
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
				return Promise.resolve({ data: undefined, error: { detail: 'none' }, response: { status: 404 } });
			if (path.endsWith('/snapshots'))
				return Promise.resolve({ data: { items: [] }, error: undefined, response: { status: 200 } });
			return Promise.resolve({ data: undefined, error: { detail: 'x' }, response: { status: 500 } });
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
});
