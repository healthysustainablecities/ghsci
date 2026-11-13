import type { ProjectDraftConfig } from './types';

export function hasText(value: unknown): value is string {
	return typeof value === 'string' && value.trim().length > 0;
}

/** Is the population raster the user's own upload? A stored file; an explicit file wins over a fetch, as in the backend.
 *  An upload preset with no file yet is not an upload: nothing is there to keep. */
export function populationIsUpload(source: ProjectDraftConfig['sources']['population']): boolean {
	return hasText(source.params.source_path);
}
