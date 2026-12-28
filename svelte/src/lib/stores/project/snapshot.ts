// Pure async helper for the project store's "no draft → adopt the latest applied
// snapshot" fallback. Extracted from ProjectStore so the reactive class only does
// state assignment: it awaits this to get a draft (or null), then commits.

import { api } from '#lib/api/client.js';
import { unwrap } from '#lib/api/submit.js';
import { defaultProjectDraft } from './defaults';
import type { ProjectDraftConfig } from './types';

/** The project's latest applied config, read from its newest snapshot, merged
 *  over the blank-project defaults — or `null` when it has no snapshots (or the
 *  body can't be parsed). Throws when the server cannot say: taken as "none", that
 *  had the project started again from blank settings. Lets the store hydrate a project that was created via
 *  apply/API (a snapshot but no draft) with its REAL config instead of blank
 *  defaults. Pure: fetches + builds the draft; the caller owns reactive state. */
export async function seedFromLatestSnapshot(id: string): Promise<ProjectDraftConfig | null> {
	const { items } = unwrap(
		await api.GET('/api/v1/projects/{project_id}/snapshots', {
			params: { path: { project_id: id } }
		})
	);
	if (items.length === 0) return null; // newest-first; [0] is the latest
	const detail = unwrap(
		await api.GET('/api/v1/projects/{project_id}/snapshots/{snapshot_id}', {
			params: { path: { project_id: id, snapshot_id: items[0].id } }
		})
	);
	// The snapshot-detail body is an untyped dict in the schema; `config_json`
	// is the serialized ProjectConfig (a JSON string, or already-parsed object).
	const raw = (detail as { config_json?: string | Record<string, unknown> }).config_json;
	if (!raw) return null;
	try {
		const parsed = typeof raw === 'string' ? JSON.parse(raw) : raw;
		return { ...defaultProjectDraft(), ...(parsed as Partial<ProjectDraftConfig>) };
	} catch (e) {
		console.error('Failed to parse snapshot config_json:', e);
		return null;
	}
}
