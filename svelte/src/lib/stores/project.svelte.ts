import { api } from '$lib/api/client';
import { problemMessage } from '$lib/api/submit';
import { untrack } from 'svelte';

/** Outcome of opening/creating a project. A discriminated union so callers can
 *  branch on success (close the selector) vs. failure (keep it open + show why)
 *  instead of guessing from swallowed errors. */
export type ProjectOpenResult = { ok: true } | { ok: false; message: string };

// The current project's draft config — a single runes-backed document, authored
// incrementally (general + region now; population/OSM later). It is a
// *partial draft*: persisted permissively to the backend via `PUT …/draft`
// and only validated as a complete ProjectConfig at apply. See
// docs/architecture/04_CONFIGURATION_MANAGEMENT.md "Draft vs snapshot".
//
// Persistence:
//   - backend draft → source of truth (survives reload / other machines)
//   - localStorage  → offline cache (instant paint) + a pointer to the
//                     current project id (resume-on-open)
// Writes ship the whole document (PUT-replace); last-write-wins is fine at
// single-user/single-machine scale (the upgrade is RFC 7386 merge-patch).
//
// A `type` (not `interface`) so it gets TypeScript's implicit index signature
// and stays assignable to the generated `DraftBody` request type (`{ name,
// codename } & { [key: string]: unknown }`) without casts.
export type ProjectDraftConfig = {
	name: string;
	codename: string;
	description: string;
	target_year: number;
	country?: {
		code: string;
	} | null;
	metric_crs?: {
		id: string;
	} | null;
	region: {
		kind: 'bounds' | 'place' | 'wkt' | 'geojson' | 'file';
		// Acquisition buffer in metres (edge-effect mitigation; default 1600 =
		// legacy, 0 = none). A region property — applies to every kind, and the
		// backend reads it from here for both the preview halo and apply.
		buffer_m?: number;
		bbox?: [number, number, number, number];
		query?: string;
		// Place kind: the resolved OSM boundary identity. Apply REQUIRES this pin
		// (both set) so a `kind="place"` region is reproducible; the region editor
		// fills it on Update via the place-resolve geocode. `which_result` is an
		// optional 1-based disambiguator among ranked geocoder matches.
		osm_type?: 'node' | 'way' | 'relation';
		osm_id?: number;
		which_result?: number;
		wkt?: string;
		crs?: string;
		geojson?: unknown;
		country_code?: string;
		// Boundary-file kind: the uploaded file's server path. CRS comes from the
		// file itself / project config — not set per-region here.
		path?: string;
		// Provenance/UI only (not forwarded to the loader): the human filename the
		// user uploaded and its size, so the editor can re-show them after a tab
		// switch and the snapshot records which file backs the region.
		original_filename?: string;
		size_bytes?: number;
	};
	sources: {
		population: {
			loader: string;
			preset: string | null;
			params: Record<string, unknown>;
		};
		// OSM is mandatory for apply. The editor can temporarily clear/reseed it
		// while switching modes; `params` carries ONLY OsmLoaderParams fields (the
		// loader is extra="forbid"). `aoi_bbox` is deliberately NOT set here —
		// OsmLoader derives it from the region at apply.
		osm?: OsmSource | null;
		// Public transport (optional). Zero or more GTFS feeds; the backend merges
		// them and applies one shared analysis window. Absent/empty = no transit
		// layer or transit-access indicators. See GtfsSourceEditor.
		gtfs?: GtfsSource[];
	};
	// How the routable street network is built from OSM (travel-mode profile +
	// topology). Top-level, typed section — replaces the former
	// sources.network_overrides dict. Omitted = walking defaults.
	street_network?: StreetNetwork;
	// Accessibility-pipeline sections (typed; replace the former
	// sources.*_overrides dicts). Omitted = backend defaults. No dedicated
	// editor yet — advanced knobs, edited via YAML; kept here so drafts
	// round-trip losslessly.
	sample_points?: SamplePointsCfg;
	indicators?: IndicatorsCfg;
	poi?: PoiCfg;
};

// Internal helper types for ProjectDraftConfig's sections. Only StreetNetwork
// (and its unions) are exported — StreetNetworkEditor consumes them; the rest
// have no external consumers.
export type NetworkProfile = 'walking' | 'cycling' | 'driving';
export type OriginModel = 'street_sample_points' | 'grid';

interface SamplePointsCfg {
	interval_m: number;
	clip_to_grid_cells: boolean;
}
// Per-indicator method/parameter config (mirrors backend
// ``project_config.indicators`` / IndicatorSettings). overrides: {slug: {param:
// value}} validated against each indicator's schema at apply; disabled: slugs to
// skip computing (one unified set; no legacy variants).
export interface IndicatorsCfg {
	overrides: Record<string, Record<string, unknown>>;
	disabled: string[];
}
interface PoiCfg {
	who_destinations_path: string | null;
	layer2_overlay_path: string | null;
	id_presets_dir: string | null;
}

export interface StreetNetwork {
	profile: NetworkProfile;
	origin_model: OriginModel;
	simplify: boolean;
	retain_all: boolean;
	connection_threshold: number | null;
	reader: 'pyrosm' | 'overpass';
}

export type OsmExtractSource = 'any' | 'Geofabrik' | 'BBBike' | 'OSMfr';

export interface OsmMetadata {
	title: string;
	attribution: string;
	license: string;
	citations: string[];
	// For an uploaded .pbf, the original filename — persisted as provenance so the
	// upload field can re-show which file backs the source after a reload (OSM
	// loader params are extra="forbid", so this rides on the source metadata).
	short_name?: string;
}

// OSM provenance is fixed and universal, so the UI supplies it as a constant.
// Required because `SourceSelection` rejects a preset-less source without
// metadata (title/attribution/license/citations) — without this an OSM source
// authored in the UI fails validation at apply. MUST mirror the backend
// canonical `OSM_DATASET_METADATA` (src/ghsci/settings/metadata.py), which the
// resolver fallback + test factory share.
export const OSM_METADATA: OsmMetadata = {
	title: 'OpenStreetMap',
	attribution: '© OpenStreetMap contributors',
	license: 'ODbL',
	citations: ['OpenStreetMap']
};

export interface OsmSource {
	loader: string;
	preset?: string | null;
	params: {
		// Upload mode: the server path of the uploaded .pbf.
		source_path?: string;
		// Download mode: which extract provider to auto-fetch from.
		osm_extract_source?: OsmExtractSource;
	};
	metadata: OsmMetadata;
}

// One GTFS feed's provenance. Mirrors the `DatasetMetadata` subset apply accepts
// for a preset-less (custom) source — `SourceSelection` requires title +
// attribution + license + at least one citation. Unlike OSM there's no universal
// constant: transit provenance is per-operator, supplied per feed by the user.
export interface GtfsMetadata {
	title: string;
	attribution: string;
	license: string;
	citations: string[];
	// The original uploaded filename — persisted so the upload field re-shows
	// which file backs the feed after a reload (GtfsLoaderParams is extra="forbid",
	// so this rides on the source metadata).
	short_name?: string;
}

// One GTFS feed source selection. `representative_date` (YYYYMMDD) is per-entry
// in the backend but logically project-wide — the editor writes the same value
// into every feed so the resolver's "all feeds agree" check passes. `fetch` is
// the reserved seam for the future Mobility Database service-fetch mode.
export interface GtfsSource {
	loader: string;
	preset?: string | null;
	params: {
		source_path?: string;
		representative_date?: string;
		time_window?: string;
		route_types?: number[] | null;
		agency_ids?: string[] | null;
		interpolate_stop_times?: boolean;
		// Service-fetch (Mode B): a feed selected from an aggregator; downloaded at
		// apply. `provider` is a string here to avoid a store↔api import cycle
		// (the typed `GtfsProvider` lives in `$lib/api/gtfs`).
		fetch?: { provider: string; feed_id: string; download_url?: string };
	};
	metadata: GtfsMetadata;
}

const ID_KEY = 'ghsci_current_project_id';
const CACHE_KEY = 'ghsci_current_project';
/** Exported for the store's tests — the timing assertions must advance fake
 *  timers by exactly this window, not a hardcoded copy that silently drifts. */
export const SAVE_DEBOUNCE_MS = 1000;
// Autosave retry: a transient failure (network blip / backend restart / 5xx)
// retries with capped exponential backoff so the red "Sync error" clears itself
// once the backend is reachable again. A 4xx (the draft itself is rejected) is
// NOT retried — the next edit re-attempts it.
const RETRY_BASE_MS = 2000;
const RETRY_MAX_MS = 30000;

/** Legacy URL-safe codename from a display name (kept for old string callers). */
function slugify(name: string): string {
	return (
		name
			.toLowerCase()
			.replace(/[^a-z0-9]+/g, '-')
			.replace(/^-+|-+$/g, '') || 'project'
	);
}

export type ProjectCreateInput = {
	name: string;
	countryCode: string;
	targetYear: number | string;
	description?: string;
};

function codenameToken(value: string): string {
	const token = value
		.normalize('NFKD')
		.replace(/[\u0300-\u036f]/g, '')
		.toLowerCase()
		.replace(/[^a-z0-9]+/g, '_')
		.replace(/_+/g, '_')
		.replace(/^_+|_+$/g, '');
	return token || 'project';
}

export function projectCodenameFrom(input: ProjectCreateInput): string {
	const country = input.countryCode
		.trim()
		.toLowerCase()
		.replace(/[^a-z]/g, '');
	const year = Number(input.targetYear);
	return `${country || 'xx'}_${codenameToken(input.name)}_${Number.isFinite(year) ? Math.trunc(year) : 'year'}_prj`;
}

function normalizeCreateInput(input: ProjectCreateInput): ProjectCreateInput {
	const name = input.name.trim();
	const countryCode = input.countryCode.trim().toUpperCase();
	const targetYear = Number(input.targetYear);
	if (!name) throw new Error('Project name is required.');
	if (!/^[A-Z]{2}$/.test(countryCode)) throw new Error('Country code must be two letters.');
	if (!Number.isInteger(targetYear) || targetYear < 1900 || targetYear > 2100) {
		throw new Error('Target year must be a whole year between 1900 and 2100.');
	}
	return {
		name,
		countryCode,
		targetYear,
		description: input.description?.trim() ?? ''
	};
}

/** Codename of the bundled Las Palmas example project (find-or-create key). */
export const LAS_PALMAS_CODENAME = 'las-palmas-example';

/** Universal source defaults shared by every seed config: a bundled population
 *  auto-fetch preset + a download-mode OSM source. OSM is mandatory (44 of 45 indicators
 *  need it); `aoi_bbox` is NOT set here — OsmLoader derives it from the region
 *  at apply. */
function defaultDraftSources(): ProjectDraftConfig['sources'] {
	return {
		population: {
			loader: 'raster_grid_loader',
			preset: 'ghsl_ghs_pop_r2023a',
			params: { fetch: { provider: 'ghsl' } }
		},
		osm: {
			loader: 'osm_loader',
			preset: null,
			params: { osm_extract_source: 'Geofabrik' },
			metadata: OSM_METADATA
		}
	};
}

/** Default street-network settings (walking; standard simplified routable graph). */
export function defaultStreetNetwork(): StreetNetwork {
	return {
		profile: 'walking',
		origin_model: 'street_sample_points',
		simplify: true,
		retain_all: false,
		connection_threshold: null,
		reader: 'overpass'
	};
}

/** Backend-matching defaults for the accessibility-pipeline sections, so a new
 *  project's draft serialises them explicitly (= prior dict-default behaviour). */
function defaultAccessPipeline(): Pick<ProjectDraftConfig, 'sample_points' | 'indicators' | 'poi'> {
	return {
		sample_points: { interval_m: 30.0, clip_to_grid_cells: false },
		// Empty per-indicator config = every indicator on its published defaults.
		indicators: { overrides: {}, disabled: [] },
		poi: { who_destinations_path: null, layer2_overlay_path: null, id_presets_dir: null }
	};
}

/** A NEW project: neutral identity (overwritten by create()'s name), region
 *  left blank (the user defines the study area), but the universal source
 *  defaults pre-filled so only the project-specific parts need attention. */
function defaultProjectDraft(): ProjectDraftConfig {
	return {
		name: 'Untitled project',
		codename: 'untitled-project',
		description: '',
		target_year: 2026,
		country: null,
		metric_crs: null,
		region: { kind: 'place' },
		sources: defaultDraftSources(),
		street_network: defaultStreetNetwork(),
		...defaultAccessPipeline()
	};
}

/** Fetch the canonical Las Palmas example config from the backend — the SINGLE
 *  source of truth (`GET /api/v1/config/example`). The backend builds it from
 *  the typed `ProjectConfig`, so it is always current-schema and the frontend no
 *  longer hand-maintains a duplicate (which is how a removed section like
 *  `open_space` used to linger in persisted example drafts). Merged over the
 *  blank-project defaults defensively. Returns `null` on a transient failure so
 *  the caller can surface a message instead of seeding a half-built example. */
async function fetchExampleDraft(): Promise<ProjectDraftConfig | null> {
	const { data, error } = await api.GET('/api/v1/config/example');
	if (error || !data) return null;
	return { ...defaultProjectDraft(), ...(data as Partial<ProjectDraftConfig>) };
}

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

	constructor() {
		// SSR render: keep static defaults; all persistence is browser-only.
		if (typeof window === 'undefined') return;

		// Resume the last-open project if there is one. No pointer = no
		// current project → the root route shows the ProjectSelector.
		const pointer = localStorage.getItem(ID_KEY);
		if (pointer) {
			this.id = pointer;
			// Instant paint from the offline cache, then let the backend draft win.
			const cached = localStorage.getItem(CACHE_KEY);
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

		this.setupAutosave();
	}

	/** Best-effort write of the latest local state to the offline cache. */
	private writeCache(json: string): void {
		try {
			localStorage.setItem(CACHE_KEY, json);
		} catch (e) {
			console.warn('LocalStorage quota exceeded; saving to backend only.', e);
		}
	}

	/** Best-effort write of the resume pointer. MUST NOT throw: the backend draft
	 *  is the source of truth, so a full/blocked localStorage can't be allowed to
	 *  abort create/adopt before the backend save runs (which would leave a dead
	 *  pointer to a project that was never persisted → 404s on open). */
	private writePointer(id: string): void {
		try {
			localStorage.setItem(ID_KEY, id);
		} catch (e) {
			console.warn('LocalStorage quota exceeded; resume pointer not saved.', e);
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
		this.id = '';
		this.config = defaultProjectDraft();
		this.lastSavedJson = JSON.stringify(this.config);
		this.syncStatus = 'synced';
		try {
			localStorage.removeItem(ID_KEY);
			localStorage.removeItem(CACHE_KEY);
		} catch {
			/* best-effort */
		}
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
				this.writePointer(id);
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
		const result = await this.saveInitialDraft(id, draft);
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
			const result = await this.saveInitialDraft(id, draft); // PUT = upsert (create or heal)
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
				this.writeCache(currentJson);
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
		try {
			const { data, error, response } = await api.GET('/api/v1/projects/{project_id}/draft', {
				params: { path: { project_id: this.id } }
			});
			if (response?.status === 404) {
				// No draft. Try the latest snapshot (a project applied via API has a
				// snapshot but no draft — don't forget it on resume); only when there's
				// neither do we drop the dangling pointer and return to the selector.
				if (!(await this.adoptFromSnapshotOr(this.id, null))) this.close();
				return;
			}
			if (error || !data) return; // transient → keep cache/defaults
			this.applyDraft(data as Partial<ProjectDraftConfig>);
		} finally {
			this.hydrating = false;
		}
	}

	/** The project's latest applied config, read from its newest snapshot, or
	 *  `null` when it has no snapshots. Lets the store hydrate a project that was
	 *  created via apply/API (a snapshot but no draft) with its REAL config
	 *  instead of blank defaults. */
	private async seedFromLatestSnapshot(id: string): Promise<ProjectDraftConfig | null> {
		const list = await api.GET('/api/v1/projects/{project_id}/snapshots', {
			params: { path: { project_id: id } }
		});
		const items = list.data?.items ?? [];
		if (items.length === 0) return null; // newest-first; [0] is the latest
		const detail = await api.GET('/api/v1/projects/{project_id}/snapshots/{snapshot_id}', {
			params: { path: { project_id: id, snapshot_id: items[0].id } }
		});
		// The snapshot-detail body is an untyped dict in the schema; `config_json`
		// is the serialized ProjectConfig (a JSON string, or already-parsed object).
		const raw = (detail.data as { config_json?: string | Record<string, unknown> } | undefined)
			?.config_json;
		if (!raw) return null;
		try {
			const parsed = typeof raw === 'string' ? JSON.parse(raw) : raw;
			return { ...defaultProjectDraft(), ...(parsed as Partial<ProjectDraftConfig>) };
		} catch (e) {
			console.error('Failed to parse snapshot config_json:', e);
			return null;
		}
	}

	/** Merge a fetched draft over defaults and make it the current document +
	 *  offline cache. The shared success-path of open()/hydrate(); does NOT touch
	 *  the resume pointer or syncStatus — those differ between the two callers. */
	private applyDraft(data: Partial<ProjectDraftConfig>): void {
		const merged = { ...defaultProjectDraft(), ...data };
		this.config = merged;
		this.lastSavedJson = JSON.stringify(this.config);
		this.writeCache(this.lastSavedJson);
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
		const config = (await this.seedFromLatestSnapshot(id)) ?? fallback;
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
		this.writePointer(this.id);
		this.writeCache(this.lastSavedJson);
		await this.saveNow();
	}

	private commitSavedDraft(id: string, config: ProjectDraftConfig): void {
		this.cancelSave();
		this.id = id;
		this.config = config;
		this.lastSavedJson = JSON.stringify(config);
		this.syncStatus = 'synced';
		this.writePointer(id);
		this.writeCache(this.lastSavedJson);
	}

	private async saveInitialDraft(
		id: string,
		config: ProjectDraftConfig
	): Promise<ProjectOpenResult> {
		try {
			const { error } = await api.PUT('/api/v1/projects/{project_id}/draft', {
				params: { path: { project_id: id } },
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
