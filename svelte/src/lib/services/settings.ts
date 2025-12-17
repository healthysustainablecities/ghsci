import { api } from '$lib/api/client';
import { notifications } from '$lib/stores/notifications.svelte';

export type JSONSchema = Record<string, unknown>;

let cachedSchema: JSONSchema | null = null;
let loadingPromise: Promise<JSONSchema> | null = null;

/**
 * Get the JSON schema for UserConfig.
 * Caches the schema to avoid repeated fetches.
 * Deduplicates concurrent requests.
 * Uses silent parameter to control notifications.
 */
export async function getSettingsSchema(options: { silent?: boolean } = {}): Promise<JSONSchema> {
	const { silent = false } = options;

	// Return cached schema immediately if available
	if (cachedSchema) {
		return cachedSchema;
	}

	// If already loading, return the existing promise (deduplication)
	if (loadingPromise) {
		return loadingPromise;
	}

	// Create new loading promise
	loadingPromise = (async () => {
		try {
			if (!silent) {
				notifications.info('Loading schema', 'Fetching configuration schema...', { timeout: 3000 });
			}

			const res = await api.GET('/api/v1/settings/schema');

			if (res.data) {
				cachedSchema = res.data as JSONSchema;

				if (!silent) {
					notifications.success('Schema loaded', 'Configuration schema loaded successfully', {
						timeout: 2000
					});
				}

				return cachedSchema;
			}

			throw new Error('No schema data returned');
		} catch (error) {
			const errorMessage = error instanceof Error ? error.message : 'Failed to load schema';

			// Always show errors, even in silent mode
			notifications.error('Failed to load schema', errorMessage);

			throw error;
		} finally {
			// Clear loading promise after completion
			loadingPromise = null;
		}
	})();

	return loadingPromise;
}

/**
 * Clear the cached schema (useful for testing or when schema might have changed).
 */
export function clearSchemaCache(): void {
	cachedSchema = null;
	loadingPromise = null;
}

/**
 * Check if schema is cached
 */
export function hasSchemaCache(): boolean {
	return cachedSchema !== null;
}

/**
 * Get cached schema without fetching (returns null if not cached)
 */
export function getCachedSchema(): JSONSchema | null {
	return cachedSchema;
}
