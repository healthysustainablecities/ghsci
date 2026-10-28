// A place picked from the place search, turned into a study area. Shared by the
// Region settings page and the create form, so a project made from a picked
// place has exactly the region it would have had if the place had been picked
// in Settings.
import { resolvePlace, type RegionInput } from '#lib/api/queries.js';
import type { PlaceCandidate } from '#lib/components/region/PlaceSearch.svelte';
import { DEFAULT_REGION_BUFFER_M } from '#lib/stores/project/defaults.js';
import * as m from '#lib/paraglide/messages.js';

type OsmType = 'node' | 'way' | 'relation';

/** A picked candidate as a `kind: "place"` region. Assembled field by field, never
 *  spread from a previous region: the draft region is a flat optional bag, so
 *  spreading a `file` region under a place pick would carry `path` into a
 *  `kind: "place"` object, which the draft stores happily and the next preview
 *  rejects. */
export function placeRegion(candidate: PlaceCandidate, bufferM: number): RegionInput {
	return {
		kind: 'place',
		query: candidate.display_name,
		...(candidate.country_code ? { country_code: candidate.country_code } : {}),
		osm_type: (candidate.osm_type ?? undefined) as OsmType | undefined,
		osm_id: candidate.osm_id ?? undefined,
		buffer_m: bufferM
	};
}

/** `region` pinned to the exact boundary the geocoder resolves it to, with the
 *  country that boundary lies in, and the resolve response (a region summary at
 *  the region's buffer). */
export async function pinPlace(region: RegionInput) {
	const bufferM = region.buffer_m ?? DEFAULT_REGION_BUFFER_M;
	const resolved = await resolvePlace({
		query: region.query ?? '',
		country_code: region.country_code ?? null,
		osm_type: region.osm_type ?? null,
		osm_id: region.osm_id ?? null,
		buffer_m: bufferM
	});
	// A pinned request goes to the geocoder's /lookup path, which answers with that
	// exact boundary. If it somehow came back as a different one, persisting it
	// would silently swap the user's study area.
	if (region.osm_id && resolved.osm_id != null && resolved.osm_id !== region.osm_id) {
		throw new Error(m.region_apply_failed());
	}
	const countryCode =
		typeof resolved.region.country_code === 'string'
			? resolved.region.country_code.toUpperCase()
			: null;
	// `resolved.region` is persist-ready and carries the buffer it was computed at,
	// but the generated client types it as an open bag, so the region is assembled
	// field by field rather than spread.
	const pinned: RegionInput = {
		kind: 'place',
		query: region.query ?? '',
		...(countryCode ? { country_code: countryCode } : {}),
		osm_type: (resolved.osm_type ?? undefined) as OsmType | undefined,
		osm_id: resolved.osm_id ?? undefined,
		buffer_m: bufferM
	};
	return { region: pinned, countryCode, resolved };
}
