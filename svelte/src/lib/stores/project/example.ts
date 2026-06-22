// Pure async helper for the project store's "Open example" flow. Extracted from
// ProjectStore so the reactive class only handles the shared-in-flight-promise +
// state commit; this fetches the canonical example draft.

import { api } from '$lib/api/client';
import { defaultProjectDraft } from './defaults';
import type { ProjectDraftConfig } from './types';

/** Fetch the canonical Las Palmas example config from the backend — the SINGLE
 *  source of truth (`GET /api/v1/config/example`). The backend builds it from
 *  the typed `ProjectConfig`, so it is always current-schema and the frontend no
 *  longer hand-maintains a duplicate (which is how a removed section like
 *  `open_space` used to linger in persisted example drafts). Merged over the
 *  blank-project defaults defensively. Returns `null` on a transient failure so
 *  the caller can surface a message instead of seeding a half-built example. */
export async function fetchExampleDraft(): Promise<ProjectDraftConfig | null> {
	const { data, error } = await api.GET('/api/v1/config/example');
	if (error || !data) return null;
	return { ...defaultProjectDraft(), ...(data as Partial<ProjectDraftConfig>) };
}
