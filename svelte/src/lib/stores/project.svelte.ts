import { api } from '$lib/api/client';
import { untrack } from 'svelte';

// The current project's config — a single runes-backed document, authored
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
export interface ProjectConfig {
	name: string;
	codename: string;
	description: string;
	target_year: number;
	country: {
		code: string;
	};
	metric_crs: {
		id: string;
	};
	region: {
		kind: 'bounds' | 'place' | 'wkt' | 'geojson' | 'file';
		bbox?: [number, number, number, number];
		query?: string;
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
	};
}

const ID_KEY = 'ghsci_current_project_id';
const CACHE_KEY = 'ghsci_current_project';
const SAVE_DEBOUNCE_MS = 1000;

/** URL-safe codename from a display name (matches the General section's rule). */
function slugify(name: string): string {
	return (
		name
			.toLowerCase()
			.replace(/[^a-z0-9]+/g, '-')
			.replace(/^-+|-+$/g, '') || 'project'
	);
}

function defaultConfig(): ProjectConfig {
	return {
		name: 'Las Palmas Region',
		codename: 'las-palmas',
		description: 'Urban indicators for Las Palmas de Gran Canaria, Spain',
		target_year: 2026,
		country: { code: 'ES' },
		metric_crs: { id: 'EPSG:32628' },
		region: { kind: 'bounds' },
		sources: {
			population: {
				loader: 'raster_grid_loader',
				preset: 'ghs_pop_2023a',
				params: { year: 2020 }
			}
		}
	};
}

class ProjectStore {
	/** Current project id (uuid). Persisted to localStorage so the app
	 *  resumes the same project on reload. */
	id = $state<string>('');
	config = $state<ProjectConfig>(defaultConfig());
	syncStatus = $state<'synced' | 'saving' | 'error'>('synced');
	lastSavedJson = $state<string>('');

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
					this.config = { ...defaultConfig(), ...JSON.parse(cached) };
				} catch (e) {
					console.error('Failed to parse cached project config:', e);
				}
			}
			this.lastSavedJson = JSON.stringify(this.config);
			void this.hydrate();
		}

		this.setupAutosave();
	}

	/** Best-effort write of the current config to the offline cache. */
	private cacheConfig(): void {
		try {
			localStorage.setItem(CACHE_KEY, this.lastSavedJson);
		} catch (e) {
			console.warn('LocalStorage quota exceeded; saving to backend only.', e);
		}
	}

	/** Forget the current project and return to the selector. Clears the
	 *  resume pointer + offline cache (used when a remembered project turns
	 *  out to no longer exist on the backend). */
	private forget(): void {
		this.id = '';
		this.config = defaultConfig();
		this.lastSavedJson = JSON.stringify(this.config);
		try {
			localStorage.removeItem(ID_KEY);
			localStorage.removeItem(CACHE_KEY);
		} catch {
			/* best-effort */
		}
	}

	/** Open an existing project (from the selector) and resume it on reload.
	 *  `identity` (name/codename, known from the project list) lets us repair a
	 *  project that exists but has no draft yet — e.g. one created before drafts
	 *  existed, or via the API — by seeding a draft instead of 404-bouncing. */
	async open(id: string, identity?: { name: string; codename: string }): Promise<void> {
		this.id = id;
		localStorage.setItem(ID_KEY, id);

		const { data, error, response } = await api.GET('/api/v1/projects/{project_id}/draft', {
			params: { path: { project_id: id } }
		});

		if (data && !error) {
			this.config = { ...defaultConfig(), ...(data as Partial<ProjectConfig>) };
			this.lastSavedJson = JSON.stringify(this.config);
			this.cacheConfig();
			return;
		}

		if (response?.status === 404) {
			// The project exists (it's in the list) but has no draft. Adopt it:
			// seed a draft from its identity + defaults and persist, so it's
			// editable now and loads normally next time.
			this.config = { ...defaultConfig(), ...(identity ?? {}) };
			this.lastSavedJson = JSON.stringify(this.config);
			this.cacheConfig();
			await this.persist();
			return;
		}

		// Transient error (network/backend down) → show defaults; don't persist.
		this.config = defaultConfig();
		this.lastSavedJson = JSON.stringify(this.config);
	}

	/** Create a new project: mint an id, seed defaults + the given name, and
	 *  persist the draft (which creates the backend project row). */
	async create(name: string): Promise<void> {
		const id = crypto.randomUUID();
		const config = { ...defaultConfig(), name, codename: slugify(name) };
		this.id = id;
		this.config = config;
		this.lastSavedJson = JSON.stringify(config);
		localStorage.setItem(ID_KEY, id);
		this.cacheConfig();
		await this.persist();
	}

	/** Autosave the whole document on change (debounced). No-op until a
	 *  project is open (`id` set) so a stray edit never creates a project. */
	private setupAutosave(): void {
		$effect.root(() => {
			$effect(() => {
				const currentJson = JSON.stringify(this.config);
				const lastSaved = untrack(() => this.lastSavedJson);
				if (!this.id || currentJson === lastSaved) return;

				this.syncStatus = 'saving';
				try {
					localStorage.setItem(CACHE_KEY, currentJson);
				} catch (e) {
					console.warn('LocalStorage quota exceeded; saving to backend only.', e);
				}
				this.lastSavedJson = currentJson;

				const timer = setTimeout(() => void this.persist(), SAVE_DEBOUNCE_MS);
				return () => clearTimeout(timer);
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
		const { data, error, response } = await api.GET('/api/v1/projects/{project_id}/draft', {
			params: { path: { project_id: this.id } }
		});
		if (response?.status === 404) {
			this.forget();
			return;
		}
		if (error || !data) return;
		const merged = { ...defaultConfig(), ...(data as Partial<ProjectConfig>) };
		this.lastSavedJson = JSON.stringify(merged);
		this.config = merged;
		this.cacheConfig();
	}

	/** Persist the current draft (whole-document PUT — permissive, partial
	 *  config allowed). */
	private async persist(): Promise<void> {
		try {
			const { error } = await api.PUT('/api/v1/projects/{project_id}/draft', {
				params: { path: { project_id: this.id } },
				body: this.config as never
			});
			this.syncStatus = error ? 'error' : 'synced';
			if (error) console.error('Failed to autosave draft to API:', error);
		} catch (err) {
			console.error('Failed to autosave draft (network error):', err);
			this.syncStatus = 'error';
		}
	}
}

export const projectStore = new ProjectStore();
