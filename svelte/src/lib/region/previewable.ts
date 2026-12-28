import type { RegionInput } from '#lib/api/queries.js';
import * as m from '#lib/paraglide/messages.js';

/** A region is complete enough to *preview* once it has the minimum its kind
 *  needs — so a fresh (empty) project doesn't auto-fire a failing preview.
 *
 *  This is the LAX predicate (a `place` only needs a query, not the resolved
 *  OSM pin) shared by the region editor and the GTFS editor's preview gate. It
 *  is deliberately NOT the same as the stricter apply-readiness check
 *  (`settings/readiness.ts:regionComplete`, which also requires `osm_type` /
 *  `osm_id` for a `place`) — keep them separate; they answer different questions. */
export function regionPreviewable(r: RegionInput | null | undefined): boolean {
	if (!r) return false;
	if (r.kind === 'bounds') return Array.isArray(r.bbox) && r.bbox.length === 4;
	if (r.kind === 'place') return !!r.query;
	if (r.kind === 'wkt') return !!r.wkt;
	if (r.kind === 'geojson') return !!r.geojson;
	if (r.kind === 'file') return !!r.path;
	return false;
}

/** The place a region is searched by; empty for every other kind. */
export function placeQuery(region: RegionInput | null | undefined): string {
	return region?.kind === 'place' ? (region.query ?? '') : '';
}

/** The boundary file a region reads, by the name it was uploaded with. */
export function regionFileName(region: RegionInput | null | undefined): string | null {
	if (region?.kind !== 'file') return null;
	return region.original_filename ?? (region.path?.split('/').filter(Boolean).pop() || null);
}

const KIND_LABELS: Record<string, () => string> = {
	place: m.region_facts_kind_place,
	file: m.region_facts_kind_file,
	bounds: m.region_facts_kind_bounds,
	wkt: m.region_facts_kind_wkt,
	geojson: m.region_facts_kind_geojson
};

/** A region kind's display name. Falls back to the raw discriminator rather than
 *  an empty string: a kind added to the backend union before this map catches up
 *  should still say something. */
export function regionKindLabel(kind: string): string {
	return KIND_LABELS[kind]?.() ?? kind;
}
