// Pure helpers + reference data for the region-value-vs-legacy comparison page
// (/parity-check). LEGACY_VALUES are the legacy Las Palmas region output, read from
// the checked-in oracle:
//   data_parity/las_palmas_2023/example_ES_Las_Palmas_2023_5000m_buffer.gpkg
//   → indicators_region layer (5000 m buffer).
// Hardcoded + project-specific — a throwaway validation view. Regenerate with fiona
// over that layer if the oracle changes.
//
// EXPECTED DELTAS (v2 vs this legacy output — residuals to understand, NOT defects):
//   pop_per_sqkm / region_population / pop_nh_pop_density / pop_walkability — v2 higher.
//     Cell-size mismatch in legacy: it warps the raster with
//     calculate_default_transform() and NO `resolution=` arg, so GDAL picks a 104.63 m
//     lattice (not the source 100 m). Resampling.nearest then gives each 104.63 m cell
//     ONE 100 m pixel's person-count, unrescaled — 10000/10947.58 = 0.9134, so ~8.7% of
//     the population evaporates. v2 reads the raster natively and keeps it, so v2 is the
//     MORE accurate side. Walkability inherits this via its z-sum.
//   intersection_count / intersections_per_sqkm — v2 ~2.2% lower (5,291 vs 5,411; same
//     area, so per_sqkm inherits it). Reference = global-indicators branch cycling-2025
//     (_03_create_network_resources.py load_intersections). TWO differences pull opposite
//     ways, so it is NOT one clean cause:
//       1. Derivation: cycling-2025 prunes short dangles (dead-end edges < interval/2)
//          then subsets to pedestrian edges before ox.consolidate_intersections(12m).
//          v2 does NEITHER (just consolidates, dead_ends=False) → pushes v2 higher.
//       2. Region aggregation: legacy (_04) SUMs per-cell counts over cells ST_Intersects
//          the study region — boundary cells whole, so it over-counts the ~100m edge band.
//          v2 polygon-clips strictly inside (shapely contains) → pushes legacy higher.
//     They partly offset; net legacy +120. To match cycling-2025 v2 would need
//     prune_short_dangles + the boundary-cell aggregation. Exact split needs running both.
//   pop_pct_access_500m_public_open_space_large_score (largest gap), pt_gtfs_freq_*,
//     convenience, open_space_any — accessibility engine gap: v2 reproduces the previous
//     legacy (v4.12.1, pandana); the new legacy (dev, pgRouting `pgr_drivingDistance` +
//     destination→node remap) is what these approach. Sparsest destination (~28 large
//     open spaces) moves most; dense ones shift +1-3%.
//   Within ~1% already: urban_sample_point_count, region_area_sqkm, fresh_food_market,
//     pt_osm_any, pop_daily_living, pt_gtfs_any, pt_any.
export const LEGACY_VALUES: Record<string, number> = {
	intersection_count: 5411,
	intersections_per_sqkm: 85.90538869347816,
	urban_sample_point_count: 33774,
	region_area_sqkm: 62.98789962184057,
	region_population: 328711,
	pop_per_sqkm: 5219,
	pop_nh_pop_density: 10155.486372776671,
	pop_nh_intersection_density: 183.0815977395992,
	pop_daily_living: 2.0173862692546174,
	pop_walkability: 0.7233062399255304,
	pop_pct_access_500m_fresh_food_market_score: 53.836358119073694,
	pop_pct_access_500m_convenience_score: 55.79472488001349,
	pop_pct_access_500m_pt_osm_any_score: 85.36052669072608,
	pop_pct_access_500m_public_open_space_any_score: 74.4169561566459,
	pop_pct_access_500m_public_open_space_large_score: 41.8207213096591,
	pop_pct_access_500m_pt_gtfs_any_score: 84.62789695001372,
	pop_pct_access_500m_pt_gtfs_freq_30_score: 80.72122862382899,
	pop_pct_access_500m_pt_gtfs_freq_20_score: 73.96785660694965,
	pop_pct_access_500m_pt_any_score: 92.10754392637456
};

// v2 slug -> the exact legacy gpkg indicators_region column it is compared against.
// Only the headline fields legacy stores under human display labels are listed; every
// other v2 slug IS the gpkg column name verbatim (see legacyColumn()).
export const LEGACY_COLUMNS: Record<string, string> = {
	region_area_sqkm: 'Area (sqkm)',
	region_population: 'Population estimate',
	pop_per_sqkm: 'Population per sqkm',
	intersection_count: 'Intersections',
	intersections_per_sqkm: 'Intersections per sqkm'
};

/** The legacy gpkg column for a v2 slug — the display label when legacy renamed it,
 *  else the slug itself (the 14 that match byte-for-byte). */
export function legacyColumn(slug: string): string {
	return LEGACY_COLUMNS[slug] ?? slug;
}

/** Percent difference of ours vs legacy, or null when legacy is 0 (undefined). */
export function pctDelta(ours: number, legacy: number): number | null {
	if (legacy === 0) return null;
	return ((ours - legacy) / legacy) * 100;
}
