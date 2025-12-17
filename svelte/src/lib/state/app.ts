import { goto } from '$app/navigation';
import * as projects from '$lib/services/projects';
import type { JSONSchema } from '$lib/services/settings';
import type { components } from '$lib/types/api';
import { SchemaHelper } from '$lib/utils/schemaUtils';
import { writable } from 'svelte/store';

type SettingsResponse = components['schemas']['SettingsResponse'];

interface AppStateShape {
	activeProject: string | null;
	settings: SettingsResponse | null;
    schema: JSONSchema | null;
    schemaHelper: SchemaHelper | null;
	loading: boolean;
	error: string | null;
	regionBounds: components['schemas']['BoundsResponse'] | null;
}

const STORAGE_KEY = 'ghsci_active_project';

function createAppState() {
	const { subscribe, set, update } = writable<AppStateShape>({
		activeProject: null,
		settings: {config: {}},
		schema: null,
        schemaHelper: null,
        loading: false,
		error: null,
		regionBounds: null
	});

	function setState(next: Partial<AppStateShape>) {
		update((prev) => ({ ...prev, ...next }));
	}

	function initFromSSR(data: {
		activeProject: string | null;
		settings: SettingsResponse | null;
		schema: JSONSchema | null;
		regionBounds?: components['schemas']['BoundsResponse'] | null;
	}) {
		set({
			activeProject: data.activeProject,
			settings: data.settings,
			schema: data.schema,
            schemaHelper: new SchemaHelper(data.schema),
			loading: false,
			error: null,
			regionBounds: data.regionBounds ?? null
		});
		if (typeof localStorage !== 'undefined' && data.activeProject) {
			localStorage.setItem(STORAGE_KEY, data.activeProject);
		}
	}

	async function refresh() {
		try {
			setState({ loading: true, error: null });
			const [{ name, error: e1 }, { data, error: e2 }] = await Promise.all([
				projects.getActiveProject(),
				projects.getSettings()
			]);
			if (e1 || e2) setState({ error: e1 ?? e2 ?? null });
			setState({ activeProject: name, settings: data ?? null });

			// Load bounds if there's an active project
			if (name) {
				const { data: bounds } = await projects.getProjectRegionBounds(name);
				setState({ regionBounds: bounds ?? null });
			} else {
				setState({ regionBounds: null });
			}

			if (typeof localStorage !== 'undefined') {
				if (name) localStorage.setItem(STORAGE_KEY, name);
				else localStorage.removeItem(STORAGE_KEY);
			}
		} catch (e) {
			setState({ error: e instanceof Error ? e.message : 'Failed to refresh app state' });
		} finally {
			setState({ loading: false });
		}
	}

	async function select(name: string) {
		try {
			setState({ loading: true, error: null });
			const err1 = await projects.selectProject(name);
			if (err1) return setState({ error: err1, loading: false });
			const err2 = await projects.reloadSettings();
			if (err2) return setState({ error: err2, loading: false });
			await refresh();

			// Load bounds after refresh
			const { data: bounds, error: boundsError } = await projects.getProjectRegionBounds(name);
			if (boundsError) {
				console.warn('Failed to resolve region bounds:', boundsError);
			}
			setState({ regionBounds: bounds ?? null });
		} catch (e) {
			setState({ error: e instanceof Error ? e.message : 'Failed to select project' });
		} finally {
			setState({ loading: false });
		}
	}

	async function close() {
		try {
			setState({ loading: true, error: null });
			const err1 = await projects.closeActiveProject();
			if (err1) return setState({ error: err1, loading: false });

			setState({ activeProject: null, settings: null, regionBounds: null });
			if (typeof localStorage !== 'undefined') localStorage.removeItem(STORAGE_KEY);

			// Navigate to home page after successful close
			goto('/');
		} catch (e) {
			setState({ error: e instanceof Error ? e.message : 'Failed to close project' });
		} finally {
			setState({ loading: false });
		}
	}

	async function remove(name: string) {
		try {
			setState({ loading: true, error: null });
			// If deleting the active project, close it first
			let current: string | null = null;
			const unsubscribe = subscribe((s) => (current = s.activeProject));
			unsubscribe();
			if (current && current === name) {
				const errClose = await projects.closeActiveProject();
				if (errClose) return setState({ error: errClose, loading: false });
				const errReload = await projects.reloadSettings();
				if (errReload) return setState({ error: errReload, loading: false });
			}
			const err = await projects.deleteProject(name);
			if (err) return setState({ error: err, loading: false });
			await refresh();
		} catch (e) {
			setState({ error: e instanceof Error ? e.message : 'Failed to delete project' });
		} finally {
			setState({ loading: false });
		}
	}

	function updateSettings(settings: SettingsResponse | null) {
		setState({ settings });
	}

	function updateSchema(schema: JSONSchema | null) {
		setState({ schema });
        setState({ schemaHelper: new SchemaHelper(schema) });
	}

	return {
		subscribe,
		initFromSSR,
		refresh,
		select,
		close,
		remove,
		updateSettings,
        updateSchema
	};
}

export const appState = createAppState();
