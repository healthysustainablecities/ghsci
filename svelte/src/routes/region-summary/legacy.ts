// Pure helpers + reference data for the temporary region-value-vs-legacy page.
// ponytail: legacy numbers are the Las Palmas reference values from the parity
// report (data_parity/parity_report_indicators_full.txt, "Region grain" block).
// Hardcoded + project-specific — acceptable for this throwaway comparison view.
// Region slugs absent here (access variants not present in Las Palmas) show blank.
//
// EXPECTED RESIDUALS (frozen-snapshot example, parity-validated 2026-07-07) —
// these rows stay flagged at a 1% threshold and are NOT defects:
//   intersection_count / intersections_per_sqkm  ~ -2.1%
//     legacy sums intersections over grid cells STRADDLING the boundary
//     (overcounts by +114); v2 counts point-in-region. Clipping legacy's own
//     7,126 consolidated points to the region gives exactly v2's 5,291.
//   pop_per_sqkm ~ +6.4%, pop_nh_pop_density ~ +8.5%
//     SAME GHS-POP R2022A tile on both sides now, but the published legacy
//     numbers embed a ~10.5% population loss from Mollweide->EPSG:5635
//     resampling; v2 ingests the raster natively and conserves it exactly
//     (census-validated). The flag means legacy is low, not v2 high.
//   pop_walkability ~ +3.6%
//     a within-city z-score sum; inherits the pop-density resample residual
//     above. pop_daily_living now sits within ~0.7% (+0.2%): the example DOES
//     ship the Guaguas GTFS feed, so its PT component is complete.
//   pop_pct_access_500m_pt_gtfs_freq_* ~ +1.9-2.5% (pt_gtfs_any/pt_any ~ +0.4%)
//     GTFS headways: legacy averages over its whole analysis window
//     (20230405-20230605) with no direction split; v2 computes one
//     representative service day (Wed 2023-04-19) and splits directions from
//     the same bundled Guaguas feed — close, not exact, by methodology. The
//     frequency-thresholded scores feel the headway method most.
// Everything else (all pop_pct_access_* rows, urban_sample_point_count)
// should sit within ~0.7% — larger deltas there mean a real regression.
export const LEGACY_VALUES: Record<string, number> = {
	intersection_count: 5405,
	intersections_per_sqkm: 85.81,
	urban_sample_point_count: 33581,
	pop_per_sqkm: 5288,
	pop_nh_pop_density: 10307.311,
	pop_nh_intersection_density: 184.858,
	pop_daily_living: 2.034,
	pop_walkability: 0.735,
	pop_pct_access_500m_fresh_food_market_score: 53.906,
	pop_pct_access_500m_convenience_score: 56.837,
	pop_pct_access_500m_pt_osm_any_score: 85.611,
	pop_pct_access_500m_public_open_space_any_score: 76.026,
	pop_pct_access_500m_public_open_space_large_score: 48.982,
	pop_pct_access_500m_pt_gtfs_any_score: 85.303,
	pop_pct_access_500m_pt_gtfs_freq_30_score: 81.438,
	pop_pct_access_500m_pt_gtfs_freq_20_score: 74.599,
	pop_pct_access_500m_pt_any_score: 92.699
};

/** Percent difference of ours vs legacy, or null when legacy is 0 (undefined). */
export function pctDelta(ours: number, legacy: number): number | null {
	if (legacy === 0) return null;
	return ((ours - legacy) / legacy) * 100;
}
