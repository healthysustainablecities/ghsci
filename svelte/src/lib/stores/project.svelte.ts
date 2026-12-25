import { api } from '#lib/api/client.js';
import { problemMessage } from '#lib/api/submit.js';
import { baseLocale, getLocale } from '#lib/paraglide/runtime.js';
import { tick, untrack } from 'svelte';

import {
	applyGrid,
	defaultProjectDraft,
	NEW_PROJECT_GRID,
	newProjectPopulation,
	normalizeCreateInput,
	projectCodenameFrom,
	SAVE_DEBOUNCE_MS,
	slugify
} from './project/defaults';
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
// are re-exported below so the public surface of `#lib/stores/project.svelte.js` is
// unchanged for the ~14 consumer files that import from it.
export type {
	GtfsSource,
	IndicatorsCfg,
	OsmExtractSource,
	OsmMetadata,
	OsmSource,
	ProjectCreateInput,
	ProjectDraftConfig,
	StreetNetwork
} from './project/types';
export { OSM_METADATA } from './project/types';
export {
	applyGrid,
	canonicalGrid,
	DEFAULT_INTERSECTION_TOLERANCE_M,
	DEFAULT_METHODOLOGY,
	defaultStreetNetwork,
	disabledThreshold,
	restoreDefaultSettings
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
//      preview/validate round-trip with a monotonic `applySeq` + `stillCurrent`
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
	private saving: Promise<void> | null = null;
	private resumed = false;
	/** Counts the calls to `open`: an answer to one given up is not applied. */
	private openings = 0;
	/** What editors hold back for a moment before writing it here. */
	// eslint-disable-next-line svelte/prefer-svelte-reactivity -- nothing is drawn from it
	private held = new Set<() => unknown>();
	/** A draft read before the move to its project: see `standBy`. */
	private standing: { id: string; draft: ProjectDraftConfig } | null = null;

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
		this.standing = null;
		this.giveUpOpening();
		// Allow the next identity to resume; the layout calls this when the
		// signed-in user changes.
		this.resumed = false;
		this.id = '';
		this.config = defaultProjectDraft();
		this.lastSavedJson = JSON.stringify(this.config);
		this.syncStatus = 'synced';
		clearPersistence();
	}

	/** Close the project a person chose to leave: an edit still waiting is saved
	 *  first. `close()` alone is for a project that is gone, or another user's. */
	async leave(): Promise<void> {
		await this.saved();
		this.close();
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
		// An edit of the project being left, still waiting for the debounce, is
		// sent first: committing the new project drops it.
		const opening = ++this.openings;
		await this.saved();
		const { data, error, response } = await api.GET('/api/v1/projects/{project_id}/draft', {
			params: { path: { project_id: id } }
		});
		if (opening !== this.openings) return { ok: false, message: '' };

		if (data && !error) {
			this.commitSavedDraft(id, withDefaults(data as Partial<ProjectDraftConfig>));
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

	/** The reader went back to the open project: one still being opened stays closed. */
	giveUpOpening(): void {
		this.openings += 1;
	}

	/** `id`'s draft, or null: the read that `open` starts with, for a page still showing
	 *  another project. Nothing changes here. */
	async readDraft(id: string): Promise<ProjectDraftConfig | null> {
		const { data, error } = await api.GET('/api/v1/projects/{project_id}/draft', {
			params: { path: { project_id: id } }
		});
		return data && !error ? withDefaults(data as Partial<ProjectDraftConfig>) : null;
	}

	/** Hold `id`'s draft for the page about to show it, which opens it with
	 *  `openStanding` in the same frame. The caller sends an edit still waiting first
	 *  (`saved`). */
	standBy(id: string, draft: ProjectDraftConfig): void {
		this.standing = { id, draft };
	}

	/** Open the project standing by; false when it is not `id`. */
	openStanding(id: string): boolean {
		const standing = this.standing;
		this.standing = null;
		if (standing?.id !== id) return false;
		this.commitSavedDraft(id, standing.draft);
		return true;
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
		// New projects record their grid, method and sample-point filters explicitly
		// (`applyGrid` below), so no later change of default can move them. HERE and only here, the one brand-new-project path:
		// `defaultProjectDraft()` is spread under every hydration, where a seed
		// would stand in for a stored draft that never chose a grid and get saved
		// back as if it had. Such drafts resolve to the backend default; the ones
		// saved under earlier defaults were pinned to those by storage migrations
		// global/0002, 0003 and 0004 (Postgres 0017, 0018 and 0025).
		const sources = { ...defaultProjectDraft().sources, population: newProjectPopulation() };
		let draft: ProjectDraftConfig;
		if (typeof input === 'string') {
			const name = input.trim();
			draft = {
				...defaultProjectDraft(),
				sources,
				name,
				codename: slugify(name)
			};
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
				sources,
				name: normalized.name,
				codename: projectCodenameFrom(normalized),
				description: normalized.description ?? '',
				target_year: Number(normalized.targetYear),
				country: { code: countryCode },
				region: normalized.region ?? { kind: 'place', country_code: countryCode }
			};
		}
		applyGrid(draft, NEW_PROJECT_GRID);
		// The report starts in its creator's language: every app language is a
		// report language, and English, the backend's default, needs no key.
		const language = getLocale();
		if (language !== baseLocale) draft.reporting = { languages: { [language]: {} } };
		const result = await this.saveInitialDraft(id, draft, true); // the user asked for a new project
		if (!result.ok) return result;
		this.commitSavedDraft(id, draft);
		return { ok: true };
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
		// A reload or a closed tab inside the debounce: the last event a page is
		// sure to see is its becoming hidden, and `keepalive` lets the request
		// outlive it. (A body over the browser's 64 KiB keepalive limit is
		// refused, which is a failed save: it is tried again as any other.)
		document.addEventListener('visibilitychange', () => {
			if (document.visibilityState !== 'hidden' || !this.pending) return;
			clearTimeout(this.saveTimer);
			void this.flush(true);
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
		this.config = withDefaults(data);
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

	/** `commit` writes what an editor still holds back: called before the settings are
	 *  sent or another project is opened, and waited for. Returns how to forget it. */
	holdBack(commit: () => unknown): () => void {
		this.held.add(commit);
		return () => void this.held.delete(commit);
	}

	/** Save an edit that is still waiting for the debounce, now. `false` when the
	 *  server does not hold the settings the page shows: a run must not start then,
	 *  because the server plans it from the draft it holds. */
	async saved(): Promise<boolean> {
		if (this.held.size) {
			await Promise.all([...this.held].map((commit) => commit()));
			await tick(); // The edit is queued by the autosave effect.
		}
		if (this.pending) {
			clearTimeout(this.saveTimer);
			await this.flush();
		}
		return this.syncStatus === 'synced';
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
	private flush(keepalive = false): Promise<void> {
		// One save in the air at a time. Two could be answered out of order: the
		// older answer then became `lastSavedJson` under a "Saved" status, and the
		// server kept whichever arrived last.
		this.saving ??= this.saveAll(keepalive).finally(() => {
			this.saving = null;
		});
		return this.saving;
	}

	/** Send `pending` until none is left or one fails. */
	private async saveAll(keepalive: boolean): Promise<void> {
		for (let pending = this.pending; pending; pending = this.pending) {
			if (!(await this.save(pending, keepalive))) return;
		}
	}

	/** One PUT. False when it failed. */
	private async save(pending: { id: string; json: string }, keepalive: boolean): Promise<boolean> {
		let transient: boolean;
		try {
			const { error, response } = await api.PUT('/api/v1/projects/{project_id}/draft', {
				params: { path: { project_id: pending.id } },
				// JSON.parse returns `any`; assert the draft shape we serialized.
				body: JSON.parse(pending.json) as ProjectDraftConfig,
				keepalive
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
				return true;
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
		return false;
	}
}

/** A stored draft is partial: what it leaves out is the default. */
const withDefaults = (draft: Partial<ProjectDraftConfig>): ProjectDraftConfig => ({
	...defaultProjectDraft(),
	...draft
});

export const projectStore = new ProjectStore();
