import { api } from '$lib/api/client';
import { problemMessage } from '$lib/api/submit';
import { untrack } from 'svelte';

import {
	defaultProjectDraft,
	normalizeCreateInput,
	projectCodenameFrom,
	SAVE_DEBOUNCE_MS,
	slugify
} from './project/defaults';
import { fetchExampleDraft } from './project/example';
import {
	clearPersistence,
	readCachedConfig,
	readPointer,
	writeCachedConfig,
	writePointer
} from './project/persistence';
import { seedFromLatestSnapshot } from './project/snapshot';
import type { ProjectCreateInput, ProjectDraftConfig } from './project/types';

// Config types live in ./project/types; pure helpers in ./project/defaults. Both
// are re-exported below so the public surface of `$lib/stores/project.svelte` is
// unchanged for the ~14 consumer files that import from it.
export type {
	GtfsMetadata,
	GtfsSource,
	IndicatorsCfg,
	NetworkProfile,
	OriginModel,
	OsmExtractSource,
	OsmMetadata,
	OsmSource,
	ProjectCreateInput,
	ProjectDraftConfig,
	ProjectOpenResult,
	StreetNetwork
} from './project/types';
export { OSM_METADATA } from './project/types';
export {
	DEFAULT_INTERSECTION_TOLERANCE_M,
	defaultProjectDraft,
	defaultStreetNetwork,
	defaultOriginThreshold,
	disabledThreshold,
	LAS_PALMAS_CODENAME,
	projectCodenameFrom,
	SAVE_DEBOUNCE_MS
} from './project/defaults';

import type { ProjectOpenResult } from './project/types';

// Autosave retry: a transient failure (network blip / backend restart / 5xx)
// retries with capped exponential backoff so the red "Sync error" clears itself
// once the backend is reachable again. A 4xx (the draft itself is rejected) is
// NOT retried — the next edit re-attempts it.
const RETRY_BASE_MS = 2000;
const RETRY_MAX_MS = 30000;

// Editor → draft write contract. The settings editors deliberately use one of
// TWO patterns (not three ad-hoc ones), each fit for purpose:
//   1. Synchronous editors (General, OSM, Network, Population) mutate
//      `projectStore.config.<path>` DIRECTLY. There is nothing to validate
//      before apply, so the edit is final the moment it's made; the autosave
//      $effect below persists it, and its cross-project `pending.id === this.id`
//      guard prevents a debounced save from landing under a switched project.
//   2. The Region editor assembles a region and commits it through an ASYNC
//      preview/validate round-trip with a monotonic `commitSeq` + `stillCurrent`
//      staleness guard — needed ONLY because its validation is async, so a slow
//      result must not clobber a newer edit (or a switched project).
// A future editor picks the pattern by whether it needs async validation; no
// shared `commitField` indirection is warranted (it would wrap a plain, already
// race-guarded assignment).
export class ProjectStore {
	/** Current project id (uuid). Persisted to localStorage so the app
	 *  resumes the same project on reload. */
	id = $state<string>('');
	config = $state<ProjectDraftConfig>(defaultProjectDraft());
	syncStatus = $state<'synced' | 'saving' | 'error'>('synced');
	/** JSON of the document the backend has CONFIRMED saved. Advanced only after
	 *  a successful PUT — so a failed save is never mistaken for saved (no silent
	 *  data loss) and the autosave keeps trying until it lands. */
	lastSavedJson = $state<string>('');
	/** True while the authoritative backend draft is being fetched + applied
	 *  (resume on open, or open() from the selector). Autosave is SUPPRESSED in
	 *  this window so the seeded/cached/default config — or any transient local
	 *  mutation made before the draft arrives — can never be PUT back over the
	 *  draft we're about to load. Without this, a save queued during a slow fetch
	 *  fires its debounce AFTER hydrate swaps the config in, silently clobbering
	 *  the loaded draft. The backend draft is the source of truth, so discarding
	 *  edits made during the (tens-of-ms) load window is correct. */
	private hydrating = $state<boolean>(false);

	/** True while a project is being resumed/loaded (constructor resume on reload,
	 *  or open() from the selector). Project-scoped route guards read this so they
	 *  don't bounce to the selector while `id` is transiently empty during the
	 *  async reload-restore — they wait until the resume settles. */
	get resuming(): boolean {
		return this.hydrating;
	}

	// `pending` is the latest document awaiting a successful save, tagged with the
	// project id it belongs to (so a debounced save can't write project A's draft
	// to project B after a switch). One timer drives both the debounce and retry.
	private saveTimer: ReturnType<typeof setTimeout> | undefined;
	private pending: { id: string; json: string } | null = null;
	private retryDelay = RETRY_BASE_MS;
	// Shared in-flight promise for `ensureExampleProject` so a double-click does
	// one create/open (idempotency guard).
	private _examplePending: Promise<ProjectOpenResult> | null = null;

	private resumed = false;

	constructor() {
		// SSR render: keep static defaults; all persistence is browser-only.
		if (typeof window === 'undefined') return;

		// Autosave only — NOT the resume, which is the half that talked to the
		// server. This class is a module singleton, so the constructor runs at
		// IMPORT time, before the app knows who (or whether) anyone is signed
		// in. Resuming here meant an anonymous browser immediately issued
		// `GET /projects/{id}/draft` for the PREVIOUS user's project and could
		// fire a `PUT` of the cached document, in a retry loop, against a
		// session that does not exist. The server refused all of it (401), so
		// nothing leaked — but a signed-out page hammering a write endpoint is
		// not something to leave running, and the cached paint also put that
		// user's project name in the shell.
		//
		// The autosave effect is inert until `this.id` is set, and the only
		// things that set it are resume, open and create — all of which now
		// happen behind the session gate or a deliberate user action. Arming it
		// here costs one registration and keeps `create()` working without
		// making every caller remember to prime the store.
		this.setupAutosave();
	}

	/** Resume the last-open project, once the session is known (§9.3).
	 *
	 *  Called from the root layout when the auth phase settles to
	 *  `authenticated` (or `disabled`, where there are no sessions at all).
	 *  Idempotent: the layout re-runs this effect on every revalidation, and a
	 *  second resume would re-fetch the draft over the user's local edits.
	 */
	resumeIfAuthenticated(): void {
		if (typeof window === 'undefined' || this.resumed) return;
		this.resumed = true;

		// No pointer = no current project → the root route shows the selector.
		const pointer = readPointer();
		if (pointer) {
			this.id = pointer;
			// Instant paint from the offline cache, then let the backend draft win.
			const cached = readCachedConfig();
			if (cached) {
				try {
					this.config = { ...defaultProjectDraft(), ...JSON.parse(cached) };
				} catch (e) {
					console.error('Failed to parse cached project config:', e);
				}
			}
			this.lastSavedJson = JSON.stringify(this.config);
			void this.hydrate();
		}
	}

	/** Cancel any queued/in-flight save (on project switch / forget) so a stale
	 *  save can't land under the new project. */
	private cancelSave(): void {
		clearTimeout(this.saveTimer);
		this.pending = null;
		this.retryDelay = RETRY_BASE_MS;
	}

	/** Leave the current project and return to the selector — the public
	 *  "close" entry point (used after the open project is deleted). Clears the
	 *  resume pointer + offline cache + any queued save. */
	close(): void {
		this.cancelSave();
		// Allow the next identity to resume; the layout calls this when the
		// signed-in user changes.
		this.resumed = false;
		this.id = '';
		this.config = defaultProjectDraft();
		this.lastSavedJson = JSON.stringify(this.config);
		this.syncStatus = 'synced';
		clearPersistence();
	}

	/** Open an existing project (from the selector) and resume it on reload.
	 *  `identity` (name/codename, known from the project list) lets us seed a
	 *  draft when a project exists only as an applied snapshot or API-created row. */
	async open(
		id: string,
		identity?: { name: string; codename: string }
	): Promise<ProjectOpenResult> {
		// Fetch-before-mutate: load the draft FIRST and only commit store state on
		// success. So the currently-open project stays visible+active during the
		// load and, on a transient failure, is left completely untouched (no blank
		// "Untitled project", no stranded resume pointer) — the caller keeps the
		// selector open and shows the message.
		const { data, error, response } = await api.GET('/api/v1/projects/{project_id}/draft', {
			params: { path: { project_id: id } }
		});

		if (data && !error) {
			this.cancelSave();
			this.id = id;
			this.hydrating = true; // applyDraft sets config+lastSavedJson atomically → no spurious save
			try {
				this.applyDraft(data as Partial<ProjectDraftConfig>);
				writePointer(id);
				this.syncStatus = 'synced';
			} finally {
				this.hydrating = false;
			}
			return { ok: true };
		}

		if (response?.status === 404) {
			// Project exists but has no draft → adopt its latest snapshot (the real
			// last-applied config, e.g. the bundled Las Palmas), else seed a blank
			// draft from identity + defaults. Either path persists a draft + the
			// resume pointer (via adoptAndSave), so it reloads normally.
			this.cancelSave();
			this.id = id;
			this.hydrating = true;
			try {
				await this.adoptFromSnapshotOr(id, { ...defaultProjectDraft(), ...(identity ?? {}) });
			} finally {
				this.hydrating = false;
			}
			return { ok: true };
		}

		// Transient error (network/backend down): leave the previous project intact.
		return { ok: false, message: problemMessage(error, 'Could not open the project.') };
	}

	/** Create a new project: mint an id, seed defaults + the given name, and
	 *  persist the draft (which creates the backend project row). The initial save
	 *  is synchronous: success means the project exists on the backend; failure
	 *  leaves the current project untouched and the selector open.
	 *
	 *  CONTRACT: the store is query-layer-agnostic, so callers that display the
	 *  project list must invalidate the `['projects']` query on success. */
	async create(input: string | ProjectCreateInput): Promise<ProjectOpenResult> {
		const id = crypto.randomUUID();
		let draft: ProjectDraftConfig;
		if (typeof input === 'string') {
			const name = input.trim();
			draft = { ...defaultProjectDraft(), name, codename: slugify(name) };
		} else {
			let normalized: ProjectCreateInput;
			try {
				normalized = normalizeCreateInput(input);
			} catch (error) {
				return {
					ok: false,
					message: error instanceof Error ? error.message : 'Invalid project details.'
				};
			}
			const countryCode = normalized.countryCode;
			draft = {
				...defaultProjectDraft(),
				name: normalized.name,
				codename: projectCodenameFrom(normalized),
				description: normalized.description ?? '',
				target_year: Number(normalized.targetYear),
				country: { code: countryCode },
				region: { kind: 'place', country_code: countryCode }
			};
		}
		const result = await this.saveInitialDraft(id, draft, true); // the user asked for a new project
		if (!result.ok) return result;
		this.commitSavedDraft(id, draft);
		return { ok: true };
	}

	/** Open the bundled Las Palmas example, creating it once if needed
	 *  (find-or-create). Idempotent: an in-flight call is shared, so a rapid
	 *  double-click does ONE create/open. Pass the example's identity (the
	 *  selector already knows it from the project list) to reuse the existing row
	 *  instead of minting a duplicate; the unique `codename` is the DB backstop.
	 *
	 *  CONTRACT: as with create(), callers must invalidate the `['projects']`
	 *  query when this creates a new row. */
	ensureExampleProject(existing?: {
		id: string;
		name: string;
		codename: string;
	}): Promise<ProjectOpenResult> {
		if (this._examplePending) return this._examplePending;
		const run = async (): Promise<ProjectOpenResult> => {
			// Always (re)seed from the canonical backend example, whether the row
			// exists or not. An example project created against an OLDER schema is
			// HEALED — its stale draft (e.g. a now-removed `open_space` section) is
			// replaced — rather than reused. The example is a canonical demo, so
			// refresh-on-open is the intended "reset to example" semantic.
			const draft = await fetchExampleDraft();
			if (!draft) return { ok: false, message: 'Could not load the example project.' };
			const id = existing?.id ?? crypto.randomUUID();
			// Create-or-heal: the example is minted when its row is absent and
			// re-seeded when it exists, so this one genuinely carries create intent.
			const result = await this.saveInitialDraft(id, draft, true);
			if (!result.ok) return result;
			this.commitSavedDraft(id, draft);
			return { ok: true };
		};
		const pending = run().finally(() => {
			this._examplePending = null;
		});
		this._examplePending = pending;
		return pending;
	}

	/** Autosave the whole document on change (debounced). No-op until a
	 *  project is open (`id` set) so a stray edit never creates a project. */
	private setupAutosave(): void {
		$effect.root(() => {
			$effect(() => {
				const currentJson = JSON.stringify(this.config);
				// Never autosave while loading the authoritative draft — see `hydrating`.
				if (this.hydrating || !this.id || currentJson === untrack(() => this.lastSavedJson)) return;

				// Offline cache reflects the latest LOCAL state immediately (the
				// backend save is what `lastSavedJson` tracks, only on success).
				writeCachedConfig(currentJson);
				// Queue a debounced backend save of the latest document.
				this.pending = { id: this.id, json: currentJson };
				this.syncStatus = 'saving';
				clearTimeout(this.saveTimer);
				this.saveTimer = setTimeout(() => void this.flush(), SAVE_DEBOUNCE_MS);
			});
		});
	}

	/** Pull the authoritative draft from the backend.
	 *  - 404 = the remembered project no longer exists (e.g. the DB was reset).
	 *    Drop the dangling pointer and fall back to the selector rather than
	 *    leaving a phantom project "open" — which would re-404 every reload and
	 *    resurrect a ghost project under that id on the first autosave.
	 *  - other errors = transient (network/backend down): keep cache/defaults. */
	private async hydrate(): Promise<void> {
		// Suppress autosave for the whole fetch+apply window (see `hydrating`).
		// Set synchronously here — the constructor's `void this.hydrate()` runs this
		// far before `setupAutosave()` registers the effect, so its first pass
		// already sees `hydrating === true`.
		this.hydrating = true;
		// The id this resume is FOR. A URL-driven open() can land while this fetch is
		// in flight; re-reading `this.id` after the await then applied the POINTER
		// project's draft under the NEW project's id, which autosave duly PUT to the
		// wrong draft.
		const pointerId = this.id;
		try {
			const { data, error, response } = await api.GET('/api/v1/projects/{project_id}/draft', {
				params: { path: { project_id: pointerId } }
			});
			if (this.id !== pointerId) return; // superseded by an open() — leave it alone
			if (response?.status === 404) {
				// No draft. Try the latest snapshot (a project applied via API has a
				// snapshot but no draft — don't forget it on resume); only when there's
				// neither do we drop the dangling pointer and return to the selector.
				if (!(await this.adoptFromSnapshotOr(pointerId, null))) this.close();
				return;
			}
			if (error || !data) return; // transient → keep cache/defaults
			this.applyDraft(data as Partial<ProjectDraftConfig>);
		} finally {
			this.hydrating = false;
		}
	}

	/** Merge a fetched draft over defaults and make it the current document +
	 *  offline cache. The shared success-path of open()/hydrate(); does NOT touch
	 *  the resume pointer or syncStatus — those differ between the two callers. */
	private applyDraft(data: Partial<ProjectDraftConfig>): void {
		const merged = { ...defaultProjectDraft(), ...data };
		this.config = merged;
		this.lastSavedJson = JSON.stringify(this.config);
		writeCachedConfig(this.lastSavedJson);
	}

	/** No draft → adopt the project's latest SNAPSHOT (its real last-applied
	 *  config) and persist it as a draft; fall back to `fallback` when there is no
	 *  snapshot. Returns false when both are absent (nothing adopted). Shared by
	 *  the 404 paths: open() passes identity defaults; hydrate() passes null and
	 *  closes the phantom project when this returns false. */
	private async adoptFromSnapshotOr(
		id: string,
		fallback: ProjectDraftConfig | null
	): Promise<boolean> {
		const config = (await seedFromLatestSnapshot(id)) ?? fallback;
		if (config === null) return false;
		await this.adoptAndSave(config);
		return true;
	}

	/** Seed `this.config` from a known-good config and persist it immediately —
	 *  the shared body of open()'s 404-adopt path.
	 *  Callers set `this.id` first. */
	private async adoptAndSave(config: ProjectDraftConfig): Promise<void> {
		this.config = config;
		this.lastSavedJson = JSON.stringify(config);
		writePointer(this.id);
		writeCachedConfig(this.lastSavedJson);
		await this.saveNow();
	}

	private commitSavedDraft(id: string, config: ProjectDraftConfig): void {
		this.cancelSave();
		this.id = id;
		this.config = config;
		this.lastSavedJson = JSON.stringify(config);
		this.syncStatus = 'synced';
		writePointer(id);
		writeCachedConfig(this.lastSavedJson);
	}

	/** `createIfAbsent` is the CREATE intent, and only the two paths where the
	 *  user actually asked for a new project pass it. The endpoint is update-only
	 *  without it: absent that gate every draft write was an upsert, so a save
	 *  against a deleted project recreated it under the blank default name. */
	private async saveInitialDraft(
		id: string,
		config: ProjectDraftConfig,
		createIfAbsent = false
	): Promise<ProjectOpenResult> {
		try {
			const { error } = await api.PUT('/api/v1/projects/{project_id}/draft', {
				params: {
					path: { project_id: id },
					query: createIfAbsent ? { create_if_absent: true } : undefined
				},
				body: config
			});
			if (!error) return { ok: true };
			return {
				ok: false,
				message: problemMessage(error, 'Could not save the project.')
			};
		} catch (err) {
			console.error('Failed to save initial project draft:', err);
			return { ok: false, message: 'Could not save the project.' };
		}
	}

	/** Save the current draft immediately (create / adopt-on-open). */
	private async saveNow(): Promise<void> {
		this.pending = { id: this.id, json: this.lastSavedJson };
		this.syncStatus = 'saving';
		await this.flush();
	}

	/** Persist `pending` to the backend (whole-document PUT — permissive, partial
	 *  config allowed). `lastSavedJson` advances ONLY on success. Transient
	 *  failures (network / 5xx) retry with capped backoff; a 4xx (the draft is
	 *  rejected) is left for the next edit to re-attempt. */
	private async flush(): Promise<void> {
		const pending = this.pending;
		if (!pending) return;

		let transient = false;
		try {
			const { error, response } = await api.PUT('/api/v1/projects/{project_id}/draft', {
				params: { path: { project_id: pending.id } },
				// JSON.parse returns `any`; assert the draft shape we serialized.
				body: JSON.parse(pending.json) as ProjectDraftConfig
			});
			if (!error) {
				// Saved. Record it for the still-current project; if a newer edit
				// arrived mid-request the effect has already queued the next save.
				this.retryDelay = RETRY_BASE_MS;
				if (pending.id === this.id) this.lastSavedJson = pending.json;
				if (this.pending === pending) {
					this.pending = null;
					this.syncStatus = 'synced';
				}
				return;
			}
			const statusCode = response?.status ?? 0;
			// 404 is now reachable and is NOT transient: the draft endpoint is
			// update-only, so it means this project was deleted (another tab, another
			// user) while it was open here. Retrying cannot help, and the old upsert
			// would have silently undone that delete. Surface the error and stop.
			transient = statusCode === 0 || statusCode >= 500;
			console.error('Failed to autosave draft to API:', error);
		} catch (err) {
			transient = true; // network failure — always worth a retry
			console.error('Failed to autosave draft (network error):', err);
		}

		this.syncStatus = 'error';
		if (transient) {
			clearTimeout(this.saveTimer);
			this.saveTimer = setTimeout(() => void this.flush(), this.retryDelay);
			this.retryDelay = Math.min(this.retryDelay * 2, RETRY_MAX_MS);
		}
	}
}

export const projectStore = new ProjectStore();
