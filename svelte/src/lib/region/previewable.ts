import type { RegionInput } from '#lib/api/queries.js';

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
