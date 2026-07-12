// Pure helpers + reference data for the temporary region-value-vs-legacy page.
// ponytail: legacy numbers are the OFFICIAL published Las Palmas reference
// (global-indicators example output, the cross-city comparison table).
// NOTE: an earlier version of this file used a LOCAL re-run
// (ghsci-example/, May-2026 dev branch) that had DRIFTED from the official
// numbers (open_space_large especially); these are the canonical published ones.
// Hardcoded + project-specific — acceptable for this throwaway comparison view.
//
// DELTAS vs official (v2 on the frozen 2023 snapshot @ HEAD) — expected residuals,
// NOT defects, flagged at 1%:
//   intersection_count / intersections_per_sqkm  ~ -1.9%
//     legacy sums intersections over grid cells STRADDLING the boundary; v2
//     counts point-in-region.
//   pop_per_sqkm ~ +7.0%, pop_nh_pop_density ~ +9.0%, pop_walkability ~ +5.3%
//     the published numbers embed a ~10.5% population loss from GHS-POP
//     Mollweide->EPSG:5635 resampling; v2 ingests the raster natively and
//     conserves it (census-validated). Walkability inherits this via its z-sum.
//   pop_pct_access_500m_pt_gtfs_freq_* ~ +2.6-3.1%
//     GTFS headways: official averages over the analysis window with no
//     direction split; v2 uses one representative service day + direction split.
//   convenience / open_space_any / pt_* ~ +1-3%: small OSM-tag / snapshot diffs.
//
// TARGET = current/next-gen legacy (dev, pgRouting engine). v2 today reproduces
// the PREVIOUS legacy (v4.12.1, pandana) exactly; the deltas below are the GAP
// to close by adopting the new accessibility method — NOT settled residuals.
//   pop_pct_access_500m_public_open_space_large_score ~ +16.7% (v2 48.96 vs
//     official 41.95) — the top gap. Open-space DEFINITION is unchanged
//     (geom_public, >=1.5 ha gate, 20m/30m entry-nodes byte-identical
//     v4.12.1..dev); what changed upstream is the accessibility engine
//     `pandana` -> pgRouting `pgr_drivingDistance` + a `build_dest_node_lookup`
//     that remaps destinations to network nodes (#612/#653). Sparsest
//     destination (~28 large spaces) moves most; dense ones shift +1-3%.
//   convenience +1.7%, open_space_any +2.9%, pt_gtfs_freq_* +2.6-3.1%: same
//     engine swap, smaller effect.
//   pop_per_sqkm/pop_nh_pop_density/pop_walkability +5-9%: the population
//     resample residual (v2 conserves the GHS-POP raster; the published number
//     loses ~10.5% to Mollweide->5635 resampling) — v2 more accurate here.
// Within ~1% already (urban_sample_point_count, fresh_food_market, pt_osm_any,
// pop_daily_living, pt_gtfs_any, pt_any).
// Official published Las Palmas (example_ES_Las_Palmas_2023) reference values.
export const LEGACY_VALUES: Record<string, number> = {
	intersection_count: 5396,
	intersections_per_sqkm: 85.667248,
	urban_sample_point_count: 33603,
	pop_per_sqkm: 5261,
	pop_nh_pop_density: 10254.669158,
	pop_nh_intersection_density: 183.444805,
	pop_daily_living: 2.01963,
	pop_walkability: 0.722737,
	pop_pct_access_500m_fresh_food_market_score: 53.926859,
	pop_pct_access_500m_convenience_score: 55.962031,
	pop_pct_access_500m_pt_osm_any_score: 85.537564,
	pop_pct_access_500m_public_open_space_any_score: 74.380672,
	pop_pct_access_500m_public_open_space_large_score: 41.954875,
	pop_pct_access_500m_pt_gtfs_any_score: 84.773706,
	pop_pct_access_500m_pt_gtfs_freq_30_score: 80.945271,
	pop_pct_access_500m_pt_gtfs_freq_20_score: 74.014996,
	pop_pct_access_500m_pt_any_score: 92.074126
};

/** Percent difference of ours vs legacy, or null when legacy is 0 (undefined). */
export function pctDelta(ours: number, legacy: number): number | null {
	if (legacy === 0) return null;
	return ((ours - legacy) / legacy) * 100;
}
