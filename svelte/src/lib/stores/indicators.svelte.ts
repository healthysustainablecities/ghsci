import { getIndicatorSchema, listIndicators } from '$lib/services/indicators';
import type { components } from '$lib/types/api';

type IndicatorSchema = components['schemas']['IndicatorSchema'];

export type IndicatorRegistry = {
	schema: IndicatorSchema | null;
	params: Record<string, unknown>;
	selected: boolean;
	lastFetched?: number;
	error?: string;
};

type IndicatorsStoreState = Record<string, IndicatorRegistry>;

interface StoredState {
	[indicatorId: string]: {
		params: Record<string, unknown>;
		selected: boolean;
	};
}

const STORAGE_KEY = 'ghsci_indicator_state';
const CACHE_DURATION = 5 * 60 * 1000; // 5 minutes
const DEBOUNCE_DELAY = 300; // 300ms

class IndicatorsStore {
	private _state = $state<IndicatorsStoreState>({});
	private lastStoredData: string | null = null;
	private debounceTimer: ReturnType<typeof setTimeout> | null = null;
	private _onStateChange?: () => void;

	constructor() {
		this.loadInitialState();
	}

	/**
	 * Set a callback to be called when state changes (for reactivity).
	 */
	set onStateChange(callback: () => void) {
		this._onStateChange = callback;
	}

	/**
	 * Exposes the internal state for direct access (Svelte 5 pattern).
	 */
	get state(): Readonly<IndicatorsStoreState> {
		return this._state;
	}

	/**
	 * Reactive state reference for components to derive from.
	 */
	get reactiveState() {
		return this._state;
	}

	/**
	 * Gets the schema for a specific indicator.
	 * @param id - The indicator ID
	 * @returns The indicator schema or null if not found
	 */
	getSchema(id: string): IndicatorSchema | null {
		return this._state[id]?.schema ?? null;
	}

	/**
	 * Gets the parameters for a specific indicator.
	 * @param id - The indicator ID
	 * @returns The indicator parameters (empty object if not found)
	 */
	getParams(id: string): Record<string, unknown> {
		return this._state[id]?.params ?? {};
	}

	/**
	 * Gets all schemas from the store.
	 * @returns Array of indicator schemas
	 */
	getAllSchemas(): IndicatorSchema[] {
		return Object.values(this._state)
			.map((registry) => registry.schema)
			.filter((schema): schema is IndicatorSchema => schema !== null);
	}

	/**
	 * Fetches the schema for a specific indicator, using cache if available.
	 * @param id - The indicator ID
	 * @param force - If true, bypasses cache and fetches fresh data
	 * @returns Promise with data and error fields
	 */
	async fetchSchema(
		id: string,
		force = false
	): Promise<{ data: IndicatorSchema | null; error: string | null }> {
		try {
			const existing = this._state[id];

			// Check cache
			if (!force && existing?.schema && existing.lastFetched) {
				const age = Date.now() - existing.lastFetched;
				if (age < CACHE_DURATION) {
					return { data: existing.schema, error: null };
				}
			}

			// Fetch from API
			const result = await getIndicatorSchema(id);
			if (result.error || !result.data) {
				const errorMsg = result.error || 'Failed to fetch indicator schema';
				console.error(`Failed to fetch schema for indicator "${id}":`, errorMsg);

				// Store error state
				const existing = this._state[id];
				this._state = {
					...this._state,
					[id]: {
						schema: existing?.schema ?? null,
						params: existing?.params || {},
						selected: existing?.selected ?? false,
						error: errorMsg
					}
				};

				return { data: null, error: errorMsg };
			}

			// Update store
			this._state = {
				...this._state,
				[id]: {
					schema: result.data,
					params: this._state[id]?.params || {},
					selected: this._state[id]?.selected ?? false,
					lastFetched: Date.now(),
					error: undefined // Clear any previous error
				}
			};

			return { data: result.data, error: null };
		} catch (e) {
			const errorMsg = e instanceof Error ? e.message : 'Unknown error occurred';
			console.error(`Unexpected error fetching schema for indicator "${id}":`, e);

			// Store error state
			this._state = {
				...this._state,
				[id]: {
					...this._state[id],
					error: errorMsg
				}
			};

			return { data: null, error: errorMsg };
		}
	}

	/**
	 * Fetches all indicator schemas.
	 * @param force - If true, bypasses cache and fetches fresh data
	 * @returns Promise with data and error fields
	 */
	async fetchAllSchemas(force = false): Promise<{ data: IndicatorSchema[]; error: string | null }> {
		try {
			const result = await listIndicators();
			if (result.error || !result.data) {
				const errorMsg = result.error || 'Failed to fetch indicator schemas';
				return { data: [], error: errorMsg };
			}

			// Update store with all schemas
			const next = { ...this._state };
			for (const schema of result.data) {
				next[schema.id] = {
					schema,
					params: this._state[schema.id]?.params || {},
					selected: this._state[schema.id]?.selected ?? false,
					lastFetched: Date.now(),
					error: undefined // Clear any previous error
				};
			}
			this._state = next;
			this._onStateChange?.();

			return { data: result.data, error: null };
		} catch (e) {
			const errorMsg = e instanceof Error ? e.message : 'Unknown error occurred';
			return { data: [], error: errorMsg };
		}
	}

	/**
	 * Sets a single parameter for an indicator (merges with existing params).
	 * @param id - The indicator ID
	 * @param key - The parameter key
	 * @param value - The parameter value
	 */
	setParam(id: string, key: string, value: unknown): void {
		const existing = this._state[id];
		this._state = {
			...this._state,
			[id]: {
				schema: existing?.schema ?? null,
				params: { ...(existing?.params || {}), [key]: value },
				selected: existing?.selected ?? false,
				lastFetched: existing?.lastFetched,
				error: existing?.error
			}
		};
		this.debouncedSave();
	}

	/**
	 * Sets multiple parameters for an indicator (merges with existing params).
	 * @param id - The indicator ID
	 * @param params - The parameters to set
	 */
	setParams(id: string, params: Record<string, unknown>): void {
		const existing = this._state[id];
		this._state = {
			...this._state,
			[id]: {
				schema: existing?.schema ?? null,
				params: { ...(existing?.params || {}), ...params },
				selected: existing?.selected ?? false,
				lastFetched: existing?.lastFetched,
				error: existing?.error
			}
		};
		this.debouncedSave();
	}

	/**
	 * Removes a single parameter from an indicator.
	 * @param id - The indicator ID
	 * @param key - The parameter key to remove
	 */
	removeParam(id: string, key: string): void {
		const existing = this._state[id];
		if (!existing?.params) return;

		const { [key]: removed, ...remainingParams } = existing.params;
		this._state = {
			...this._state,
			[id]: {
				schema: existing.schema,
				params: remainingParams,
				selected: existing.selected,
				lastFetched: existing.lastFetched,
				error: existing.error
			}
		};
		this.debouncedSave();
	}

	/**
	 * Clears all parameters for an indicator.
	 * @param id - The indicator ID
	 */
	clearParams(id: string): void {
		const existing = this._state[id];
		this._state = {
			...this._state,
			[id]: {
				schema: existing?.schema ?? null,
				params: {},
				selected: existing?.selected ?? false,
				lastFetched: existing?.lastFetched,
				error: existing?.error
			}
		};
		this.debouncedSave();
	}

	/**
	 * Clears the cache for specific indicators or all indicators.
	 * @param id - Optional indicator ID to clear cache for, clears all if not provided
	 */
	clearCache(id?: string): void {
		if (id) {
			const existing = this._state[id];
			if (existing) {
				this._state = {
					...this._state,
					[id]: {
						...existing,
						lastFetched: undefined
					}
				};
			}
		} else {
			const next = { ...this._state };
			for (const key in next) {
				next[key] = {
					...next[key],
					lastFetched: undefined
				};
			}
			this._state = next;
			this._onStateChange?.();
		}
	}

	/**
	 * Check if an indicator is selected.
	 * @param id - The indicator ID
	 * @returns true if selected, false otherwise
	 */
	isSelected(id: string): boolean {
		return this._state[id]?.selected ?? false;
	}

	/**
	 * Set selection state for an indicator.
	 * @param id - The indicator ID
	 * @param selected - Selection state
	 */
	setSelected(id: string, selected: boolean): void {
		const existing = this._state[id];
		this._state = {
			...this._state,
			[id]: {
				schema: existing?.schema ?? null,
				params: existing?.params || {},
				selected,
				lastFetched: existing?.lastFetched,
				error: existing?.error
			}
		};
		this.debouncedSave();
	}

	/**
	 * Get all selected indicator IDs.
	 * @returns Array of indicator IDs that are selected
	 */
	getSelectedIds(): string[] {
		return Object.entries(this._state)
			.filter(([_, registry]) => registry.selected)
			.map(([id]) => id);
	}

	/**
	 * Select multiple indicators.
	 * @param ids - Array of indicator IDs to select
	 */
	selectAll(ids: string[]): void {
		const next = { ...this._state };
		for (const id of ids) {
			if (next[id]) {
				next[id] = { ...next[id], selected: true };
			}
		}
		this._state = next;
		this.debouncedSave();
		this._onStateChange?.();
	}

	/**
	 * Deselect multiple indicators.
	 * @param ids - Array of indicator IDs to deselect
	 */
	deselectAll(ids: string[]): void {
		const next = { ...this._state };
		for (const id of ids) {
			if (next[id]) {
				next[id] = { ...next[id], selected: false };
			}
		}
		this._state = next;
		this.debouncedSave();
		this._onStateChange?.();
	}

	/**
	 * Loads initial state from localStorage.
	 */
	private loadInitialState(): void {
		const stored = this.loadFromStorage();

		const initialState: IndicatorsStoreState = {};
		for (const [id, storedData] of Object.entries(stored)) {
			initialState[id] = {
				schema: null, // Will be fetched on demand
				params: this.validateParams(storedData.params, null), // Basic validation without schema
				selected: storedData.selected ?? false
			};
		}

		this._state = initialState;
	}

	/**
	 * Loads state from localStorage with error handling.
	 */
	private loadFromStorage(): StoredState {
		if (typeof localStorage === 'undefined') return {};

		try {
			const stored = localStorage.getItem(STORAGE_KEY);
			if (!stored) return {};

			const parsed = JSON.parse(stored);
			if (!this.isValidStoredState(parsed)) {
				console.warn('Invalid localStorage data format, ignoring');
				return {};
			}

			return parsed;
		} catch (e) {
			console.warn('Failed to load indicator state from storage:', e);
			return {};
		}
	}

	/**
	 * Saves state to localStorage with debouncing and error handling.
	 */
	private saveToStorage(): void {
		if (typeof localStorage === 'undefined') return;

		try {
			const stateToStore: StoredState = {};

			for (const [id, registry] of Object.entries(this._state)) {
				stateToStore[id] = {
					params: registry.params,
					selected: registry.selected
				};
			}

			const serialized = JSON.stringify(stateToStore);
			if (serialized !== this.lastStoredData) {
				localStorage.setItem(STORAGE_KEY, serialized);
				this.lastStoredData = serialized;
			}
		} catch (e) {
			if (e instanceof DOMException && e.code === 22) {
				// QUOTA_EXCEEDED_ERR
				console.warn('localStorage quota exceeded, could not save indicator state');
			} else {
				console.warn('Failed to save indicator state to storage:', e);
			}
		}
	}

	/**
	 * Debounces the save operation.
	 */
	private debouncedSave(): void {
		if (this.debounceTimer) {
			clearTimeout(this.debounceTimer);
		}

		this.debounceTimer = setTimeout(() => {
			this.saveToStorage();
		}, DEBOUNCE_DELAY);
	}

	/**
	 * Validates parameters against a schema.
	 * @param params - The parameters to validate
	 * @param schema - The schema to validate against (null for basic validation)
	 */
	private validateParams(params: unknown, schema: IndicatorSchema | null): Record<string, unknown> {
		if (!this.isValidParamsObject(params)) {
			console.warn('Invalid params format, using empty object');
			return {};
		}

		if (!schema?.parameters) {
			return params; // Basic validation only
		}

		// Advanced validation against schema would go here
		// For now, just return the params
		return params;
	}

	/**
	 * Type guard for stored state.
	 */
	private isValidStoredState(value: unknown): value is StoredState {
		if (typeof value !== 'object' || value === null || Array.isArray(value)) {
			return false;
		}

		for (const entry of Object.values(value)) {
			if (
				typeof entry !== 'object' ||
				entry === null ||
				Array.isArray(entry) ||
				typeof entry.params !== 'object' ||
				typeof entry.selected !== 'boolean'
			) {
				return false;
			}
		}

		return true;
	}

	/**
	 * Type guard for parameter objects.
	 */
	private isValidParamsObject(value: unknown): value is Record<string, Record<string, unknown>> {
		return typeof value === 'object' && value !== null && !Array.isArray(value);
	}
}

export const indicatorsStore = new IndicatorsStore();
