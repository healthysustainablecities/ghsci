import { api } from '#lib/api/client.js';
import { problemMessage, settled } from '#lib/api/submit.js';
import * as m from '#lib/paraglide/messages.js';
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
/** A browser refuses a `keepalive` request whose body is over 64 KiB. */
const fitsKeepalive = (json: string) => new Blob([json]).size < 60_000;

/** A project's settings as the server holds them. `version` is their ETag: a save names
 *  the one it was made on, and the server refuses to replace any other. */
interface StoredDraft {
	config: ProjectDraftConfig;
	version: string | null;
}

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
	/** Why the last edit is not on the server; null when it is, or is on its way.
	 *  `outdated`: the settings were changed elsewhere since this page read them, and only
	 *  `reload` helps. `reason`: what the server refused; null when it did not answer, and
	 *  the save is tried again. */
	failure = $state<{ outdated: boolean; reason: string | null } | null>(null);
	/** Goes up when other settings take the place of the open project's: pages that took
	 *  them once start over. */
	loads = $state(0);
	private version: string | null = null;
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
	/** The last save nobody answered. It may have arrived, so it is sent again, as it was,
	 *  before anything newer: the server takes the same document twice, and its answer
	 *  names the version the newer one is made on. */
	private unanswered: { id: string; json: string } | null = null;
	/** The server holds other settings than `lastSavedJson`: undoing back to those is an
	 *  edit like any other. */
	private conflict = false;
	private retryDelay = RETRY_BASE_MS;
	private saving: Promise<void> | null = null;
	private resumed = false;
	private catchingUp = false;
	/** Counts the calls to `open`: an answer to one given up is not applied. */
	private openings = 0;
	/** What editors hold back for a moment before writing it here. */
	// eslint-disable-next-line svelte/prefer-svelte-reactivity -- nothing is drawn from it
	private held = new Set<() => unknown>();
	/** A draft read before the move to its project: see `standBy`. */
	private standing: { id: string; draft: StoredDraft } | null = null;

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
		this.unanswered = null;
		this.conflict = false;
		this.retryDelay = RETRY_BASE_MS;
	}

	/** Save this page's settings over the ones saved elsewhere (`failure.outdated`). */
	async keepMine(): Promise<void> {
		const { id } = this;
		await this.saving;
		if (id !== this.id) return;
		this.version = null;
		this.failure = null;
		await this.saveNow();
	}

	/** Send what is still waiting. False when the server did not take it: leaving the
	 *  project now would lose it. */
	private async settledEdits(): Promise<boolean> {
		await this.saved();
		return !this.pending && !this.unanswered;
	}

	private unsaved(): ProjectOpenResult {
		return {
			ok: false,
			unsaved: true,
			message: m.project_unsaved({
				// The name the project is known by: the one on the page may be what was refused.
				name: (JSON.parse(this.lastSavedJson) as ProjectDraftConfig).name,
				reason: this.failure?.reason ?? ''
			})
		};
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
		this.failure = null;
		this.version = null;
		clearPersistence();
	}

	/** Close the project a person chose to leave: an edit still waiting is saved
	 *  first, and false says that it could not be, so the project stays open. `close()`
	 *  alone is for a project that is gone, or another user's. */
	async leave(): Promise<boolean> {
		if (!(await this.settledEdits())) return false;
		this.close();
		return true;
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
		const edits = await this.settledEdits();
		if (opening !== this.openings) return { ok: false, message: '' };
		if (!edits) return this.unsaved();
		const { draft, error, response } = await fetchDraft(id);
		if (opening !== this.openings) return { ok: false, message: '' };

		if (draft) {
			this.commitSavedDraft(id, draft);
			return { ok: true };
		}

		if (response?.status === 404) {
			// Project exists but has no draft → adopt its latest snapshot (the real
			// last-applied config, e.g. the bundled Las Palmas), else seed a blank
			// draft from identity + defaults. Either path persists a draft + the
			// resume pointer (via adoptAndSave), so it reloads normally.
			let config: ProjectDraftConfig | null;
			try {
				config = await seedFromLatestSnapshot(id);
			} catch (e) {
				return { ok: false, message: problemMessage(e, 'Could not open the project.') };
			}
			if (opening !== this.openings) return { ok: false, message: '' };
			await this.adoptAndSave(id, config ?? { ...defaultProjectDraft(), ...(identity ?? {}) });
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
	async readDraft(id: string): Promise<StoredDraft | null> {
		return (await fetchDraft(id)).draft;
	}

	/** Put the settings the server holds in place of the page's, whose unsaved edits are
	 *  given up. False when they cannot be read: then nothing changes. */
	async reload(): Promise<boolean> {
		const { id } = this;
		for (;;) {
			await this.saving; // What was sent cannot be called back.
			clearTimeout(this.saveTimer); // What was not is not sent now.
			const { version } = this;
			const { draft } = await fetchDraft(id);
			if (id !== this.id) return false;
			if (!draft) {
				if (this.pending || this.unanswered) this.retryLater();
				return false;
			}
			if (this.saving || version !== this.version) continue; // Saved meanwhile.
			this.replace(id, draft);
			return true;
		}
	}

	/** Another tab may have saved while this one was not in use: show its settings before
	 *  an edit is made on the old ones. An edit under way here comes first. */
	private async catchUp(): Promise<void> {
		const { id } = this;
		if (!id || !this.version || this.hydrating || this.failure || this.catchingUp) return;
		this.catchingUp = true;
		try {
			if (!(await this.saved())) return;
			const { version } = this;
			const { draft } = await fetchDraft(id);
			// An edit made meanwhile goes first; the server says if it is in conflict.
			if (!draft || id !== this.id || !(await this.saved())) return;
			if (version === this.version && draft.version !== version) this.replace(id, draft);
		} finally {
			this.catchingUp = false;
		}
	}

	private replace(id: string, draft: StoredDraft): void {
		// What an editor holds back belongs to the settings that go: it is written to them
		// now, or it would be written over the new ones as the editor closes.
		for (const commit of this.held) void commit();
		this.commitSavedDraft(id, draft);
		this.loads += 1;
	}

	/** Hold `id`'s draft for the page about to show it, which opens it with
	 *  `openStanding` in the same frame. The caller sends an edit still waiting first
	 *  (`saved`). */
	standBy(id: string, draft: StoredDraft): void {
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
		if (!(await this.settledEdits())) return this.unsaved();
		applyGrid(draft, NEW_PROJECT_GRID);
		// The report starts in its creator's language: every app language is a
		// report language, and English, the backend's default, needs no key.
		const language = getLocale();
		if (language !== baseLocale) draft.reporting = { languages: { [language]: {} } };
		const result = await this.saveInitialDraft(id, draft, true); // the user asked for a new project
		if (!result.ok) return result;
		this.commitSavedDraft(id, { config: draft, version: result.version });
		return { ok: true };
	}

	/** Autosave the whole document on change (debounced). No-op until a
	 *  project is open (`id` set) so a stray edit never creates a project. */
	private setupAutosave(): void {
		$effect.root(() => {
			$effect(() => {
				const currentJson = JSON.stringify(this.config);
				// Never autosave while loading the authoritative draft — see `hydrating`.
				if (this.hydrating || !this.id) return;
				const savedJson = untrack(() => this.lastSavedJson);
				// Already saved, or already on its way.
				if (currentJson === (this.pending?.json ?? savedJson)) return;

				// Offline cache reflects the latest LOCAL state immediately (the
				// backend save is what `lastSavedJson` tracks, only on success).
				writeCachedConfig(currentJson);
				if (currentJson === savedJson && !this.saving && !this.unanswered && !this.conflict) {
					// Undone before it was sent: there is nothing left to save.
					this.cancelSave();
					this.failure = null;
					this.syncStatus = 'synced';
					return;
				}
				// Queue a debounced backend save of the latest document.
				this.pending = { id: this.id, json: currentJson };
				this.syncStatus = 'saving';
				clearTimeout(this.saveTimer);
				this.saveTimer = setTimeout(() => void this.flush(), SAVE_DEBOUNCE_MS);
			});
		});
		// A reload or a closed tab inside the debounce: the last event a page is
		// sure to see is its becoming hidden, and `keepalive` lets the request
		// outlive it.
		document.addEventListener('visibilitychange', () => {
			if (document.visibilityState === 'visible') return void this.catchUp();
			if (!this.pending) return;
			clearTimeout(this.saveTimer);
			void this.flush(true);
		});
		window.addEventListener('focus', () => void this.catchUp());
		// What that request cannot carry, or the server already refused, goes with the
		// page: the browser asks first.
		window.addEventListener('beforeunload', (event) => {
			if (this.pending && (this.failure || this.saving || !fitsKeepalive(this.pending.json)))
				event.preventDefault();
		});
	}

	/** Pull the authoritative draft from the backend.
	 *  - 404 = the remembered project no longer exists (e.g. the DB was reset).
	 *    Drop the dangling pointer and fall back to the selector rather than
	 *    leaving a phantom project "open" — which would re-404 every reload and
	 *    resurrect a ghost project under that id on the first autosave.
	 *  - other errors = transient (network/backend down): nothing is open. Kept open, the
	 *    cached or blank document would be saved over the real one by the next edit. The
	 *    pointer stays, and the project layout opens the project its address names. */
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
			const { draft, response } = await fetchDraft(pointerId);
			if (this.id !== pointerId) return; // superseded by an open() — leave it alone
			if (response?.status === 404) {
				// No draft. Try the latest snapshot (a project applied via API has a
				// snapshot but no draft — don't forget it on resume); only when there's
				// neither do we drop the dangling pointer and return to the selector.
				const config = await seedFromLatestSnapshot(pointerId);
				if (this.id !== pointerId) return;
				if (config) await this.adoptAndSave(pointerId, config);
				else {
					// Not `close()`: another project may be opening by now.
					this.forgetResumed();
					clearPersistence();
				}
				return;
			}
			if (draft) this.commitSavedDraft(pointerId, draft);
			else this.forgetResumed();
		} catch (e) {
			console.error('Failed to read the project to resume:', e);
			if (this.id === pointerId) this.forgetResumed();
		} finally {
			this.hydrating = false;
		}
	}

	private forgetResumed(): void {
		this.id = '';
		this.config = defaultProjectDraft();
		this.lastSavedJson = JSON.stringify(this.config);
	}

	/** No draft → take `config` (the latest run's settings, or a new project's) and
	 *  save it as one. */
	private async adoptAndSave(id: string, config: ProjectDraftConfig): Promise<void> {
		this.commitSavedDraft(id, { config, version: null });
		await this.saveNow();
	}

	private commitSavedDraft(id: string, { config, version }: StoredDraft): void {
		this.cancelSave();
		this.hydrating = false;
		this.id = id;
		this.config = config;
		this.version = version;
		this.lastSavedJson = JSON.stringify(config);
		this.syncStatus = 'synced';
		this.failure = null;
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
	): Promise<{ ok: true; version: string | null } | { ok: false; message: string }> {
		try {
			const { error, response } = await api.PUT('/api/v1/projects/{project_id}/draft', {
				params: {
					path: { project_id: id },
					query: createIfAbsent ? { create_if_absent: true } : undefined
				},
				body: config
			});
			if (!error) return { ok: true, version: versionOf(response) };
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
		if (this.held.size) await Promise.all([...this.held].map((commit) => commit()));
		await tick(); // An edit is queued by the autosave effect.
		if (this.pending || this.unanswered) {
			clearTimeout(this.saveTimer);
			await this.flush();
		}
		return this.syncStatus === 'synced';
	}

	/** Save the current draft immediately, whatever the server holds. */
	private async saveNow(): Promise<void> {
		clearTimeout(this.saveTimer);
		this.pending = { id: this.id, json: JSON.stringify(this.config) };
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

	/** Send what waits until nothing is left or the server does not answer. A refusal
	 *  stops only the document refused: a newer one may be the correction. */
	private async saveAll(keepalive: boolean): Promise<void> {
		for (let next = this.unanswered ?? this.pending; next; next = this.unanswered ?? this.pending) {
			if (!(await this.save(next, keepalive))) return;
		}
	}

	/** One PUT. False when there is nothing more to send for now. */
	private async save(pending: { id: string; json: string }, keepalive: boolean): Promise<boolean> {
		let transient = true; // no answer, or the server is in trouble: worth a retry
		let lost = true; // it may have arrived all the same
		try {
			const { error, response } = await api.PUT('/api/v1/projects/{project_id}/draft', {
				params: {
					path: { project_id: pending.id },
					header: this.version ? { 'if-match': this.version } : undefined
				},
				// JSON.parse returns `any`; assert the draft shape we serialized.
				body: JSON.parse(pending.json) as ProjectDraftConfig,
				keepalive: keepalive && fitsKeepalive(pending.json)
			});
			if (!error) {
				// Saved. Record it for the still-current project; if a newer edit
				// arrived mid-request the effect has already queued the next save.
				this.retryDelay = RETRY_BASE_MS;
				if (pending.id === this.id) {
					this.lastSavedJson = pending.json;
					this.version = versionOf(response);
					this.failure = null;
					this.conflict = false;
				}
				if (this.unanswered === pending) this.unanswered = null;
				if (this.pending?.json === pending.json) this.pending = null;
				if (!this.pending) this.syncStatus = 'synced';
				return true;
			}
			// Another project is open by now: this is not about its settings.
			if (pending.id !== this.id) return true;
			const statusCode = response?.status ?? 0;
			// 404 is now reachable and is NOT transient: the draft endpoint is
			// update-only, so it means this project was deleted (another tab, another
			// user) while it was open here. Retrying cannot help, and the old upsert
			// would have silently undone that delete. Surface the error and stop.
			transient = statusCode === 0 || statusCode >= 500;
			lost = [0, 502, 504].includes(statusCode); // a proxy's word, not the server's
			if (statusCode === 404) this.pending = null; // and nothing is left to keep
			if (statusCode === 412) this.conflict = true;
			this.failure = {
				outdated: statusCode === 412,
				reason: transient ? null : problemMessage(error)
			};
			console.error('Failed to autosave draft to API:', error);
		} catch (err) {
			if (pending.id !== this.id) return true;
			this.failure = { outdated: false, reason: null };
			console.error('Failed to autosave draft (network error):', err);
		}

		this.syncStatus = 'error';
		this.unanswered = lost ? pending : null;
		if (transient) {
			this.retryLater();
			return false;
		}
		return !!this.pending && this.pending !== pending;
	}

	private retryLater(): void {
		clearTimeout(this.saveTimer);
		this.saveTimer = setTimeout(() => void this.flush(), this.retryDelay);
		this.retryDelay = Math.min(this.retryDelay * 2, RETRY_MAX_MS);
	}
}

/** A stored draft is partial: what it leaves out is the default. */
const withDefaults = (draft: Partial<ProjectDraftConfig>): ProjectDraftConfig => ({
	...defaultProjectDraft(),
	...draft
});

/** Without the mark of a proxy that compressed the answer: one version, one name. */
const versionOf = (response?: Response): string | null =>
	response?.headers?.get('etag')?.replace(/^W\//, '') ?? null;

/** `id`'s settings, or null and why: a request nobody answered is an error too. */
async function fetchDraft(id: string) {
	const { data, error, response } = await settled(
		api.GET('/api/v1/projects/{project_id}/draft', { params: { path: { project_id: id } } })
	);
	const draft: StoredDraft | null =
		data && !error
			? { config: withDefaults(data as Partial<ProjectDraftConfig>), version: versionOf(response) }
			: null;
	return { draft, error, response };
}

export const projectStore = new ProjectStore();
