import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// Control the draft PUT + GET so we can simulate transient failures and the
// draft/snapshot hydration paths.
const { put, get } = vi.hoisted(() => ({ put: vi.fn(), get: vi.fn() }));
vi.mock('$lib/api/client', () => ({
	api: { PUT: put, GET: get, POST: vi.fn() }
}));

import { flushSync } from 'svelte';
import {
	projectCodenameFrom,
	projectStore,
	ProjectStore,
	SAVE_DEBOUNCE_MS
} from './project.svelte';

// The canonical example the backend serves from GET /api/v1/config/example — the
// single source of truth the "Open example" flow seeds from. A complete,
// current-schema config (no removed `open_space` section).
const EXAMPLE = {
	name: 'Las Palmas (example)',
	codename: 'las-palmas-example',
	description: 'Example project — Las Palmas de Gran Canaria, Spain.',
	target_year: 2026,
	country: { code: 'ES' },
	metric_crs: null,
	region: { kind: 'bounds', bbox: [-15.47, 28.06, -15.33, 28.18] },
	sources: {
		population: {
			loader: 'raster_grid_loader',
			preset: 'ghsl_ghs_pop_r2023a',
			params: { fetch: { provider: 'ghsl' } }
		},
		osm: { loader: 'osm_loader', preset: null, params: { osm_extract_source: 'Geofabrik' } }
	}
};

describe('Open example uses the canonical backend example (single source of truth)', () => {
	beforeEach(() => {
		localStorage.clear();
		put.mockReset();
		get.mockReset();
		projectStore.close();
	});

	it('seeds + persists the example from GET /config/example (no hand-built TS copy)', async () => {
		get.mockResolvedValueOnce({ data: EXAMPLE, error: null }); // /config/example
		put.mockResolvedValueOnce({ error: null }); // draft upsert
		const result = await projectStore.ensureExampleProject();
		expect(result.ok).toBe(true);
		expect(get).toHaveBeenCalledWith('/api/v1/config/example');
		// Persisted as the draft, and metric_crs stays null (backend auto-picks UTM).
		expect(put.mock.calls[0][1].body.codename).toBe('las-palmas-example');
		expect(put.mock.calls[0][1].body.metric_crs).toBeNull();
		expect(projectStore.config.metric_crs).toBeNull();
	});

	it('heals an EXISTING example by re-seeding the canonical draft, not reusing its stale one', async () => {
		get.mockResolvedValueOnce({ data: EXAMPLE, error: null });
		put.mockResolvedValueOnce({ error: null });
		const result = await projectStore.ensureExampleProject({
			id: 'existing-id',
			name: 'Las Palmas (example)',
			codename: 'las-palmas-example'
		});
		expect(result.ok).toBe(true);
		// It fetched the canonical config and upserted it onto the existing row —
		// it did NOT just open() the (possibly stale) stored draft.
		expect(get).toHaveBeenCalledWith('/api/v1/config/example');
		expect(put.mock.calls[0][1].params.path.project_id).toBe('existing-id');
	});
});

describe('ProjectStore autosave resilience', () => {
	beforeEach(() => {
		localStorage.clear();
		put.mockReset();
		get.mockReset();
		vi.useFakeTimers();
		projectStore.close();
	});
	afterEach(() => {
		vi.useRealTimers();
	});

	it('retries a transient save failure (network / 5xx) until it succeeds', async () => {
		put
			.mockResolvedValueOnce({ error: undefined, response: { status: 200 } })
			.mockResolvedValueOnce({ error: { detail: 'boom' }, response: { status: 503 } })
			.mockResolvedValueOnce({ error: undefined, response: { status: 200 } });

		await projectStore.create('Retry Test');
		expect(projectStore.syncStatus).toBe('synced');

		projectStore.config.description = 'autosave me';
		flushSync();
		await vi.advanceTimersByTimeAsync(SAVE_DEBOUNCE_MS + 100);
		expect(put).toHaveBeenCalledTimes(2);
		expect(projectStore.syncStatus).toBe('error');

		await vi.advanceTimersByTimeAsync(2000); // backoff elapses → retry succeeds
		expect(put).toHaveBeenCalledTimes(3);
		expect(projectStore.syncStatus).toBe('synced');
	});

	it('does NOT retry a 4xx — the draft is rejected; the next edit re-attempts', async () => {
		put
			.mockResolvedValueOnce({ error: undefined, response: { status: 200 } })
			.mockResolvedValueOnce({ error: { detail: 'bad' }, response: { status: 422 } });

		await projectStore.create('Bad Draft');
		projectStore.config.description = 'bad autosave';
		flushSync();
		await vi.advanceTimersByTimeAsync(SAVE_DEBOUNCE_MS + 100);
		expect(put).toHaveBeenCalledTimes(2);
		expect(projectStore.syncStatus).toBe('error');

		await vi.advanceTimersByTimeAsync(60_000); // well past any backoff window
		expect(put).toHaveBeenCalledTimes(2); // never retried
	});

	it('create() failure returns {ok:false} and does not open a local-only project', async () => {
		put.mockResolvedValue({ error: { detail: 'down' }, response: { status: 503 } });

		const res = await projectStore.create('Not Saved');

		expect(res.ok).toBe(false);
		expect(projectStore.id).toBe('');
		expect(projectStore.config.name).toBe('Untitled project');
		expect(localStorage.getItem('ghsci_current_project_id')).toBeNull();
	});

	it('create() seeds country, target year, region country bias and generated codename', async () => {
		put.mockResolvedValue({ error: undefined, response: { status: 200 } });

		const res = await projectStore.create({
			name: 'Turin Mobility',
			countryCode: 'IT',
			targetYear: 2026
		});

		expect(res).toEqual({ ok: true });
		expect(projectStore.config.codename).toBe('it_turin_mobility_2026_prj');
		expect(projectStore.config.country).toEqual({ code: 'IT' });
		expect(projectStore.config.region).toMatchObject({ kind: 'place', country_code: 'IT' });
		expect(projectStore.config.target_year).toBe(2026);
		expect(put.mock.calls[0][1].body.codename).toBe('it_turin_mobility_2026_prj');
	});

	it('projectCodenameFrom normalizes names into the required underscore format', () => {
		expect(
			projectCodenameFrom({
				name: ' São Paulo Mobility ',
				countryCode: 'BR',
				targetYear: 2040
			})
		).toBe('br_sao_paulo_mobility_2040_prj');
	});

	it('ensureExampleProject() failure returns {ok:false} and does not create a local-only example', async () => {
		// Canonical config fetch succeeds; the draft SAVE fails (backend down).
		get.mockResolvedValue({ data: EXAMPLE, error: undefined, response: { status: 200 } });
		put.mockResolvedValue({ error: { detail: 'down' }, response: { status: 503 } });

		const res = await projectStore.ensureExampleProject();

		expect(res.ok).toBe(false);
		expect(projectStore.id).toBe('');
		expect(projectStore.config.codename).toBe('untitled-project');
		expect(localStorage.getItem('ghsci_current_project_id')).toBeNull();
	});

	it('ensureExampleProject seeds an apply-ready Las Palmas config (auto-fetch, no upload)', async () => {
		get.mockResolvedValue({ data: EXAMPLE, error: undefined, response: { status: 200 } });
		put.mockResolvedValue({ error: undefined, response: { status: 200 } });

		const res = await projectStore.ensureExampleProject();
		expect(res).toEqual({ ok: true });
		expect(put).toHaveBeenCalledTimes(1);
		expect(projectStore.syncStatus).toBe('synced');
		expect(projectStore.config.codename).toBe('las-palmas-example');
		// Real region (explicit bbox) so it validates out of the box.
		expect(projectStore.config.region.bbox).toBeDefined();
		// Apply-ready: population AUTO-FETCHES (GHSL) with NO uploaded source_path,
		// so "Open example → Explore" builds with zero setup.
		const pop = projectStore.config.sources.population;
		expect((pop.params as { fetch?: { provider?: string } }).fetch?.provider).toBe('ghsl');
		expect((pop.params as { source_path?: string }).source_path).toBeUndefined();
	});

	it('ensureExampleProject is idempotent: a double-click does ONE create', async () => {
		get.mockResolvedValue({ data: EXAMPLE, error: undefined, response: { status: 200 } });
		put.mockResolvedValue({ error: undefined, response: { status: 200 } });

		// Fire twice without awaiting the first — the in-flight guard shares the promise.
		const [a, b] = await Promise.all([
			projectStore.ensureExampleProject(),
			projectStore.ensureExampleProject()
		]);
		expect(a).toEqual({ ok: true });
		expect(b).toEqual({ ok: true });
		expect(put).toHaveBeenCalledTimes(1); // one create/save, not two
	});

	it('ensureExampleProject(existing) heals the row in place (reuses id, re-seeds canonical)', async () => {
		// The existing row's stored draft may be STALE (older schema). Opening the
		// example re-seeds the canonical config onto the SAME id rather than reusing
		// the stale draft — that is the self-heal that fixes the removed-section bug.
		get.mockResolvedValue({ data: EXAMPLE, error: undefined, response: { status: 200 } });
		put.mockResolvedValue({ error: undefined, response: { status: 200 } });
		const res = await projectStore.ensureExampleProject({
			id: 'example-1',
			name: 'Las Palmas (example)',
			codename: 'las-palmas-example'
		});
		expect(res).toEqual({ ok: true });
		expect(projectStore.id).toBe('example-1'); // reused, not a fresh UUID
		expect(put).toHaveBeenCalledTimes(1); // canonical config upserted onto the row
		expect(put.mock.calls[0][1].params.path.project_id).toBe('example-1');
	});

	it('open() returns ok and adopts the draft on success', async () => {
		get.mockResolvedValue({
			data: { name: 'Opened', codename: 'opened' },
			error: undefined,
			response: { status: 200 }
		});
		const res = await projectStore.open('proj-ok', { name: 'Opened', codename: 'opened' });
		expect(res).toEqual({ ok: true });
		expect(projectStore.id).toBe('proj-ok');
		expect(projectStore.config.name).toBe('Opened');
	});

	it('open() failure returns {ok:false} and leaves the previous project untouched', async () => {
		// Seed an active project.
		put.mockResolvedValue({ error: undefined, response: { status: 200 } });
		await projectStore.create('Active One');
		const prevId = projectStore.id;
		const prevName = projectStore.config.name;

		// The next open's draft GET fails transiently (backend down).
		get.mockResolvedValue({
			data: undefined,
			error: { detail: 'backend down' },
			response: { status: 500 }
		});
		const res = await projectStore.open('proj-broken', { name: 'X', codename: 'x' });

		expect(res.ok).toBe(false);
		if (!res.ok) expect(res.message).toBeTruthy();
		// Previous project preserved — NOT a blank Untitled project, NOT switched.
		expect(projectStore.id).toBe(prevId);
		expect(projectStore.config.name).toBe(prevName);
	});

	// Regression: opening a project that was created via apply/API (a snapshot but
	// NO draft — e.g. the bundled Las Palmas) must hydrate its REAL config from the
	// latest snapshot, not blank default draft ("Untitled project"), and persist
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
		expect(projectStore.config.street_network?.profile).toBe('ghsci_pedestrian');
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
		store.resumeIfAuthenticated(); // was the constructor before §9.3
		flushSync(); // autosave effect's first pass (config is still the blank default)
		await vi.advanceTimersByTimeAsync(0); // hydrate() resolves and applies the draft
		flushSync();
		await vi.advanceTimersByTimeAsync(SAVE_DEBOUNCE_MS + 100); // any debounced save would fire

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
		store.resumeIfAuthenticated(); // was the constructor before §9.3
		flushSync(); // effect's first pass: config === lastSaved → no save

		// Local config changes while the backend draft is still in flight.
		store.config.name = 'Local-while-loading';
		flushSync();

		// The authoritative backend draft arrives and is applied.
		d.resolve({ data: complete, error: undefined, response: { status: 200 } });
		await vi.advanceTimersByTimeAsync(0);
		flushSync();
		// Any stale debounce timer would fire here, AFTER hydrate.
		await vi.advanceTimersByTimeAsync(SAVE_DEBOUNCE_MS + 100);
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

// The draft endpoint is update-only unless asked to create, because it used to
// upsert: a PUT to any id conjured that project. Creation is an intent, so only
// the paths where the user actually asked for a new project may carry the flag —
// autosave must never send it, or a project deleted in another tab comes back
// under whatever this tab still holds.
describe('create intent is explicit on the draft PUT', () => {
	beforeEach(() => {
		localStorage.clear();
		put.mockReset();
		get.mockReset();
		put.mockResolvedValue({ error: undefined, response: { status: 200 } });
		projectStore.close();
		vi.useFakeTimers();
	});

	afterEach(() => {
		vi.useRealTimers();
	});

	/** The `create_if_absent` query value of each recorded PUT, in order. */
	function putCreateFlags(): (boolean | undefined)[] {
		return put.mock.calls.map(
			(c: unknown[]) =>
				(c[1] as { params?: { query?: { create_if_absent?: boolean } } }).params?.query
					?.create_if_absent
		);
	}

	it('creating a project asks to create', async () => {
		const res = await projectStore.create({
			name: 'Turin',
			countryCode: 'IT',
			targetYear: '2026'
		});

		expect(res.ok).toBe(true);
		expect(putCreateFlags()).toEqual([true]);
	});

	it('autosaving an open project does NOT ask to create', async () => {
		await projectStore.create({ name: 'Turin', countryCode: 'IT', targetYear: '2026' });
		put.mockClear();

		projectStore.config = { ...projectStore.config, target_year: 2031 };
		flushSync();
		await vi.advanceTimersByTimeAsync(SAVE_DEBOUNCE_MS + 100);

		expect(put).toHaveBeenCalled();
		// Undefined, not false: the flag is omitted entirely rather than sent off.
		expect(putCreateFlags().every((f) => f === undefined)).toBe(true);
	});

	it('adopting an existing project with no draft does NOT ask to create', async () => {
		// A real project whose draft 404s: adopt it, but never create it. If the
		// row is gone the save fails, which is the point — it must not reappear.
		get.mockImplementation((path: string) =>
			Promise.resolve(
				path.includes('/draft')
					? { data: undefined, error: {}, response: { status: 404 } }
					: { data: { items: [] }, error: undefined, response: { status: 200 } }
			)
		);

		await projectStore.open('11111111-1111-1111-1111-111111111111', {
			name: 'Fresh City',
			codename: 'fresh-city'
		});

		expect(put).toHaveBeenCalled();
		expect(putCreateFlags().every((f) => f === undefined)).toBe(true);
	});
});

describe('resumption waits for the session (21_MULTI_USER.md §9.3)', () => {
	beforeEach(() => {
		localStorage.clear();
		put.mockReset();
		get.mockReset();
		vi.useFakeTimers();
	});

	afterEach(() => {
		vi.useRealTimers();
	});

	it('constructing the store touches the network for nothing', async () => {
		// The defect this pins was visible only in the server log: a signed-out
		// browser issuing `GET /projects/{id}/draft` and `PUT .../draft` for the
		// PREVIOUS user's project, in a 401 retry loop, because the store is a
		// module singleton and resumed from localStorage at IMPORT time — before
		// /me had resolved. The server refused it all, but a signed-out page must
		// not be hammering a write endpoint at all.
		localStorage.setItem('ghsci_current_project_id', 'previous-users-project');

		const store = new ProjectStore();
		flushSync();
		await vi.advanceTimersByTimeAsync(SAVE_DEBOUNCE_MS + 100);

		expect(get).not.toHaveBeenCalled();
		expect(put).not.toHaveBeenCalled();
		expect(store.id).toBe('');
	});

	it('resumes once the session is known', async () => {
		get.mockResolvedValue({
			data: { config: { ...EXAMPLE, name: 'Resumed' } },
			error: undefined,
			response: { status: 200 }
		});
		localStorage.setItem('ghsci_current_project_id', 'mine-1');

		const store = new ProjectStore();
		store.resumeIfAuthenticated();
		flushSync();
		await vi.advanceTimersByTimeAsync(0);

		expect(get).toHaveBeenCalled();
		expect(store.id).toBe('mine-1');
	});

	it('a second call does not re-fetch over local edits', async () => {
		// The layout re-runs its effect on every /me revalidation — on tab focus,
		// for instance — and a resume that fired each time would pull the backend
		// draft back over whatever the user had just typed.
		get.mockResolvedValue({
			data: { config: EXAMPLE },
			error: undefined,
			response: { status: 200 }
		});
		localStorage.setItem('ghsci_current_project_id', 'mine-1');

		const store = new ProjectStore();
		store.resumeIfAuthenticated();
		await vi.advanceTimersByTimeAsync(0);
		const calls = get.mock.calls.length;

		store.resumeIfAuthenticated();
		await vi.advanceTimersByTimeAsync(0);

		expect(get.mock.calls.length).toBe(calls);
	});
});
