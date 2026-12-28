import type { ProjectDraftConfig } from '#lib/stores/project.svelte.js';
import { hasText } from '#lib/stores/project/population.js';
import type { SettingId } from './registry.js';

/** The APPLY gate for a study area: a place also needs its resolved OSM pin, because a
 *  run refuses a bare name. Stricter than `regionPreviewable`, which only asks whether a
 *  boundary can be DRAWN; the study area page uses both, one per question. */
export function regionComplete(region: ProjectDraftConfig['region'] | null | undefined): boolean {
	switch (region?.kind) {
		case 'place':
			return hasText(region.query) && hasText(region.osm_type) && typeof region.osm_id === 'number';
		case 'bounds':
			return region.bbox?.length === 4;
		case 'file':
			return hasText(region.path);
		case 'wkt':
			return hasText(region.wkt);
		case 'geojson':
			return hasText((region.geojson as { type?: unknown } | null | undefined)?.type);
		default:
			return false;
	}
}

const MET: Partial<Record<SettingId, (config: ProjectDraftConfig) => boolean>> = {
	name: ({ name }) => hasText(name),
	country: ({ country }) => /^[A-Z]{2}$/.test(country?.code ?? ''),
	'target-year': ({ target_year: year }) => Number.isInteger(year) && year >= 1900 && year <= 2100,
	boundary: ({ region }) => regionComplete(region),
	'own-areas': ({ custom_areas: areas }) => !areas?.report_by_areas || hasText(areas.path),
	population: ({ sources: { population } }) =>
		hasText(population?.params?.source_path) || !!population?.params?.fetch,
	streets: ({ sources: { osm } }) =>
		hasText(osm?.params?.source_path) || hasText(osm?.params?.osm_extract_source),
	timetables: ({ sources: { gtfs = [] } }) =>
		gtfs.every(({ params }) => hasText(params?.source_path) || !!params?.fetch?.feed_id)
};

/** What a run cannot start without, in the order of the pages. */
export const needs = (config: ProjectDraftConfig): SettingId[] =>
	(Object.keys(MET) as SettingId[]).filter((id) => !MET[id]!(config));
