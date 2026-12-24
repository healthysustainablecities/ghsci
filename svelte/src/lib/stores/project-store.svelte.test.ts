import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// Control the draft PUT + GET so we can simulate transient failures and the
// draft/snapshot hydration paths.
const { put, get } = vi.hoisted(() => ({ put: vi.fn(), get: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({
	api: { PUT: put, GET: get, POST: vi.fn() }
}));
// The app's language, which a new project's report starts in.
const locale = vi.hoisted(() => ({ current: 'en' }));
vi.mock('#lib/paraglide/runtime.js', async (importOriginal) => ({
	...(await importOriginal<typeof import('#lib/paraglide/runtime.js')>()),
	getLocale: () => locale.current
}));

import { flushSync } from 'svelte';
import { expectConsoleOutput } from '#lib/test/consoleGuard.js';
import { projectStore, ProjectStore } from './project.svelte';
import { projectCodenameFrom, SAVE_DEBOUNCE_MS } from './project/defaults';

// A complete, current-schema config to drive the store against (no removed
// `open_space` section). Deliberately still the OLD `las-palmas-example`
// identity: these tests exercise loading and saving a config the store did not
// author, and a project created before templates is exactly that case.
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
		expectConsoleOutput(/Failed to autosave draft to API: .*boom/);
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
		expectConsoleOutput(/Failed to autosave draft to API: .*bad/);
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

	it('create() seeds the legacy settings — and ONLY create() does', async () => {
		// New projects record their method, grid and filters explicitly, so no later
		// change of default can move them. The seed must live in create() alone:
		// defaultProjectDraft() is spread into every hydration path, where a seed
		// would stand in for a stored draft that never chose a grid and be saved
		// back as if it had.
		put.mockResolvedValue({ error: undefined, response: { status: 200 } });

		await projectStore.create('Fresh Start');
		await projectStore.create({ name: 'Turin', countryCode: 'IT', targetYear: 2026 });
		expect(put).toHaveBeenCalledTimes(2);
		for (const [, { body }] of put.mock.calls) {
			expect(body.methodology).toBe('legacy_v4_16');
			expect(body.aggregation).toEqual({ method: 'legacy_grid' });
			expect(body.sample_points).toMatchObject({
				clip_to_grid_cells: true,
				exclude_open_space: true,
				origin_pop_threshold: { enabled: true, value: 1, on_missing: 'drop' }
			});
		}

		const { defaultProjectDraft } = await import('#lib/stores/project/defaults.js');
		expect(defaultProjectDraft().aggregation).toBeUndefined();
		expect(defaultProjectDraft().methodology).toBeUndefined();
		expect(defaultProjectDraft().sample_points?.clip_to_grid_cells).toBe(false);
	});

	it('create() starts on WorldPop; a stored draft with no sources does not switch to it', async () => {
		put.mockResolvedValue({ error: undefined, response: { status: 200 } });
		const worldpop = {
			loader: 'raster_grid_loader',
			preset: 'worldpop_r2025a',
			params: { fetch: { provider: 'worldpop' } }
		};

		await projectStore.create('By name');
		await projectStore.create({ name: 'Turin', countryCode: 'IT', targetYear: 2026 });
		for (const [, { body }] of put.mock.calls) {
			expect(body.sources.population).toEqual(worldpop);
			expect(body.sources.osm.loader).toBe('osm_loader');
		}
		expect(put).toHaveBeenCalledTimes(2);

		get.mockResolvedValue({
			data: { name: 'Old', codename: 'old' },
			error: undefined,
			response: { status: 200 }
		});
		await projectStore.open('proj-old', { name: 'Old', codename: 'old' });
		expect(projectStore.config.sources.population.preset).toBe('ghsl_ghs_pop_r2023a');
	});

	it("create() starts the report in its creator's language", async () => {
		put.mockResolvedValue({ error: undefined, response: { status: 200 } });

		await projectStore.create('In English');
		// English is the backend's default report language: nothing to record.
		expect(put.mock.calls[0][1].body.reporting).toBeUndefined();

		locale.current = 'es';
		try {
			await projectStore.create('En español');
		} finally {
			locale.current = 'en';
		}
		expect(put.mock.calls[1][1].body.reporting).toEqual({ languages: { es: {} } });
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

	it('an edit an editor holds back goes to its own project before another opens', async () => {
		put.mockResolvedValue({ error: undefined, response: { status: 200 } });
		get.mockResolvedValue({ data: { ...EXAMPLE, name: 'B' }, response: { status: 200 } });
		await projectStore.create('A');
		const a = projectStore.id;
		put.mockClear();
		const forget = projectStore.holdBack(async () => {
			await Promise.resolve();
			projectStore.config.description = 'held back';
		});
		await projectStore.open('b');
		forget();
		await vi.advanceTimersByTimeAsync(SAVE_DEBOUNCE_MS + 100);
		expect(put).toHaveBeenCalledTimes(1);
		const [, init] = put.mock.calls[0];
		expect(init.params.path.project_id).toBe(a);
		expect(init.body.description).toBe('held back');
		expect(projectStore.config.name).toBe('B');
	});

	it('an opening given up changes nothing when its answer comes', async () => {
		put.mockResolvedValue({ error: undefined, response: { status: 200 } });
		await projectStore.create('A');
		const a = projectStore.id;
		let answer: (value: unknown) => void = () => {};
		get.mockReturnValue(new Promise((resolve) => (answer = resolve)));
		const opening = projectStore.open('b');
		await vi.advanceTimersByTimeAsync(0);
		projectStore.giveUpOpening();
		answer({ data: EXAMPLE, response: { status: 200 } });
		expect((await opening).ok).toBe(false);
		expect(projectStore.id).toBe(a);
		expect(projectStore.config.name).toBe('A');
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

	// Two saves in the air at once.
	it('a slow save answered after a newer one does not become the saved draft', async () => {
		put.mockResolvedValueOnce({ error: undefined, response: { status: 200 } });
		await projectStore.create('Overlap');
		const first = deferred<unknown>();
		const second = deferred<unknown>();
		put.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);

		projectStore.config.description = 'A';
		flushSync();
		await vi.advanceTimersByTimeAsync(SAVE_DEBOUNCE_MS + 100); // PUT "A" leaves, slow
		projectStore.config.description = 'B';
		flushSync();
		await vi.advanceTimersByTimeAsync(SAVE_DEBOUNCE_MS + 100);
		// One save at a time: "B" waits for the answer to "A".
		expect(put.mock.calls.map((c) => c[1].body.description)).toEqual(['', 'A']);

		first.resolve({ error: undefined, response: { status: 200 } });
		await vi.advanceTimersByTimeAsync(0);
		expect(put.mock.calls.map((c) => c[1].body.description)).toEqual(['', 'A', 'B']);
		expect(projectStore.syncStatus).toBe('saving');
		second.resolve({ error: undefined, response: { status: 200 } });
		await vi.advanceTimersByTimeAsync(0);

		expect(projectStore.syncStatus).toBe('synced');
		expect(JSON.parse(projectStore.lastSavedJson).description).toBe('B');
	});

	// An edit still inside the debounce when the project is left.
	const descriptions = () => put.mock.calls.map((c) => c[1].body.description);

	it('switching project first saves an edit still waiting, under its own project', async () => {
		put.mockResolvedValue({ error: undefined, response: { status: 200 } });
		await projectStore.create('First');
		const first = projectStore.id;
		projectStore.config.description = 'typed just before the switch';
		flushSync();
		get.mockResolvedValue({
			data: { name: 'Other', codename: 'other' },
			error: undefined,
			response: { status: 200 }
		});

		await projectStore.open('other', { name: 'Other', codename: 'other' });

		expect(descriptions()).toEqual(['', 'typed just before the switch']);
		expect(put.mock.calls[1][1].params.path.project_id).toBe(first);
		expect(projectStore.id).toBe('other');
	});

	it('leave() saves an edit still waiting, then closes', async () => {
		put.mockResolvedValue({ error: undefined, response: { status: 200 } });
		await projectStore.create('First');
		projectStore.config.description = 'typed just before closing';
		flushSync();

		await projectStore.leave();

		expect(descriptions()).toEqual(['', 'typed just before closing']);
		expect(projectStore.id).toBe('');
	});

	it('a page being hidden sends an edit still waiting, in a request that outlives it', async () => {
		put.mockResolvedValue({ error: undefined, response: { status: 200 } });
		await projectStore.create('First');
		projectStore.config.description = 'typed just before a reload';
		flushSync();
		const hidden = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
		try {
			document.dispatchEvent(new Event('visibilitychange'));
			await vi.advanceTimersByTimeAsync(0);
		} finally {
			hidden.mockRestore();
		}

		expect(descriptions()).toEqual(['', 'typed just before a reload']);
		expect(put.mock.calls[1][1].keepalive).toBe(true);
		await vi.advanceTimersByTimeAsync(SAVE_DEBOUNCE_MS + 100);
		expect(put).toHaveBeenCalledTimes(2); // not sent a second time by the debounce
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
