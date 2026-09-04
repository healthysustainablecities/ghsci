# Methodology comparison
Arms: `v0_all.jsonl` (legacy_v0) vs `v1_all.jsonl` (v1), 9 case(s) in both.

**254 published (case, indicator) pairs moved; 52 are bit-identical.**

## Largest movers

The city figures that move most, biggest first. A flip is a decision about these numbers, so they lead rather than sit inside a per-city table — anything here is a published figure changing under readers who did not ask for a new methodology.

| city                      | indicator                                         | v0        | v1        | change  | attributed to                                                                                                                         |
|---------------------------|---------------------------------------------------|-----------|-----------|---------|---------------------------------------------------------------------------------------------------------------------------------------|
| monaco/baseline           | pop_pct_access_500m_public_open_space_large_score | 48.81     | 23.89     | -51.06% | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| valletta/baseline         | pop_walkability                                   | -0.06309  | -0.03758  | +40.43% | composite of the two densities and daily living, so it inherits PR6-PR10; a z-sum also amplifies component shifts                     |
| vaduz/baseline            | pop_walkability                                   | 0.626     | 0.8198    | +30.95% | composite of the two densities and daily living, so it inherits PR6-PR10; a z-sum also amplifies component shifts                     |
| monaco/baseline           | urban_sample_point_count                          | 6575      | 4593      | -30.14% | PR7 junction dedup (coincident sample points at a junction collapse to one) — this is a change to the SUPPORT, not to anyone's access |
| port-louis/baseline       | pop_pct_access_500m_public_open_space_large_score | 1.292     | 0.9283    | -28.14% | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| reykjavik/baseline        | urban_sample_point_count                          | 7.011e+04 | 5.265e+04 | -24.91% | PR7 junction dedup (coincident sample points at a junction collapse to one) — this is a change to the SUPPORT, not to anyone's access |
| ljubljana/baseline        | urban_sample_point_count                          | 1.335e+05 | 1.01e+05  | -24.33% | PR7 junction dedup (coincident sample points at a junction collapse to one) — this is a change to the SUPPORT, not to anyone's access |
| valletta/baseline         | urban_sample_point_count                          | 1479      | 1133      | -23.39% | PR7 junction dedup (coincident sample points at a junction collapse to one) — this is a change to the SUPPORT, not to anyone's access |
| nicosia/baseline          | pop_walkability                                   | 0.5557    | 0.6855    | +23.35% | composite of the two densities and daily living, so it inherits PR6-PR10; a z-sum also amplifies component shifts                     |
| ljubljana/baseline        | pop_walkability                                   | 0.86      | 1.058     | +22.98% | composite of the two densities and daily living, so it inherits PR6-PR10; a z-sum also amplifies component shifts                     |
| vaduz/baseline            | urban_sample_point_count                          | 6357      | 4956      | -22.04% | PR7 junction dedup (coincident sample points at a junction collapse to one) — this is a change to the SUPPORT, not to anyone's access |
| podgorica/baseline        | pop_walkability                                   | 0.7918    | 0.9516    | +20.18% | composite of the two densities and daily living, so it inherits PR6-PR10; a z-sum also amplifies component shifts                     |
| nicosia/baseline          | urban_sample_point_count                          | 1.695e+04 | 1.354e+04 | -20.12% | PR7 junction dedup (coincident sample points at a junction collapse to one) — this is a change to the SUPPORT, not to anyone's access |
| andorra-la-vella/baseline | urban_sample_point_count                          | 6056      | 4913      | -18.87% | PR7 junction dedup (coincident sample points at a junction collapse to one) — this is a change to the SUPPORT, not to anyone's access |
| podgorica/baseline        | urban_sample_point_count                          | 4.217e+04 | 3.44e+04  | -18.42% | PR7 junction dedup (coincident sample points at a junction collapse to one) — this is a change to the SUPPORT, not to anyone's access |

## andorra-la-vella/baseline

### Region grain — the published city figures

| indicator                                         | v0     | v1    | change  | attributed to                                                                                                                         |
|---------------------------------------------------|--------|-------|---------|---------------------------------------------------------------------------------------------------------------------------------------|
| pop_daily_living                                  | 2.243  | 2.217 | -1.18%  | sum of three access components, so it inherits PR6/PR8/PR9                                                                            |
| pop_nh_intersection_density                       | 173.1  | 173.2 | +0.04%  | PR7 component retention + edge-intersection truncation + junction dedup — all three change which nodes and edges exist                |
| pop_nh_pop_density                                | 8865   | 8870  | +0.05%  | PR7 component retention + edge-intersection truncation (network shape) reaching a different set of cells                              |
| pop_pct_access_500m_convenience_score             | 65.96  | 68.34 | +3.61%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_fresh_food_market_score       | 60.43  | 63.47 | +5.03%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_pt_any_score                  | 81.97  | 83.31 | +1.63%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_pt_gtfs_any_score             | —      | —     | —       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pop_pct_access_500m_pt_gtfs_freq_20_score         | —      | —     | —       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pop_pct_access_500m_pt_gtfs_freq_30_score         | —      | —     | —       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pop_pct_access_500m_pt_osm_any_score              | 81.97  | 83.31 | +1.63%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_public_open_space_any_score   | 98.53  | 95.45 | -3.13%  | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| pop_pct_access_500m_public_open_space_large_score | 63.24  | 54.21 | -14.28% | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| pop_walkability                                   | 0.9001 | 1.033 | +14.76% | composite of the two densities and daily living, so it inherits PR6-PR10; a z-sum also amplifies component shifts                     |
| urban_sample_point_count                          | 6056   | 4913  | -18.87% | PR7 junction dedup (coincident sample points at a junction collapse to one) — this is a change to the SUPPORT, not to anyone's access |

### Grid grain — range and cell count

| indicator                                     | v0 range          | v1 range         | cells       | attributed to                                                                                                                         |
|-----------------------------------------------|-------------------|------------------|-------------|---------------------------------------------------------------------------------------------------------------------------------------|
| grid_sample_point_count                       | 0 … 83            | 0 … 52           | 2579 → 2579 | PR7 junction dedup (coincident sample points at a junction collapse to one) — this is a change to the SUPPORT, not to anyone's access |
| local_daily_living                            | 0 … 3             | 0 … 3            | 445 → 445   | sum of three access components, so it inherits PR6/PR8/PR9                                                                            |
| local_nh_intersection_density                 | 16.7 … 210        | 16.7 … 209.7     | 445 → 445   | PR7 component retention + edge-intersection truncation + junction dedup — all three change which nodes and edges exist                |
| local_nh_population_density                   | 169.5 … 1.391e+04 | 169.5 … 1.39e+04 | 445 → 445   | **UNATTRIBUTED — needs a hand check**                                                                                                 |
| local_walkability                             | -7.992 … 3.787    | -7.755 … 3.916   | 445 → 445   | composite of the two densities and daily living, so it inherits PR6-PR10; a z-sum also amplifies component shifts                     |
| pct_access_500m_convenience_score             | 0 … 100           | 0 … 100          | 2579 → 2579 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_fresh_food_market_score       | 0 … 100           | 0 … 100          | 2579 → 2579 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_pt_any_score                  | 0 … 100           | 0 … 100          | 2579 → 2579 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_pt_gtfs_any_score             | — … —             | — … —            | 0 → 0       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pct_access_500m_pt_gtfs_freq_20_score         | — … —             | — … —            | 0 → 0       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pct_access_500m_pt_gtfs_freq_30_score         | — … —             | — … —            | 0 → 0       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pct_access_500m_pt_osm_any_score              | 0 … 100           | 0 … 100          | 2579 → 2579 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_public_open_space_any_score   | 0 … 100           | 0 … 100          | 2579 → 2579 | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| pct_access_500m_public_open_space_large_score | 0 … 100           | 0 … 100          | 2579 → 2579 | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |

Bit-identical under both methodologies (6): `intersection_count`, `intersections_per_sqkm`, `pop_per_sqkm`, `population_per_sqkm`, `region_area_sqkm`, `region_population`

## ljubljana/baseline

### Region grain — the published city figures

| indicator                                         | v0        | v1       | change  | attributed to                                                                                                                         |
|---------------------------------------------------|-----------|----------|---------|---------------------------------------------------------------------------------------------------------------------------------------|
| pop_daily_living                                  | 2.093     | 2.064    | -1.42%  | sum of three access components, so it inherits PR6/PR8/PR9                                                                            |
| pop_nh_intersection_density                       | 173.5     | 173.5    | +0.01%  | PR7 component retention + edge-intersection truncation + junction dedup — all three change which nodes and edges exist                |
| pop_nh_pop_density                                | 5335      | 5335     | +0.01%  | PR7 component retention + edge-intersection truncation (network shape) reaching a different set of cells                              |
| pop_pct_access_500m_convenience_score             | 47.25     | 47.48    | +0.50%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_fresh_food_market_score       | 65.72     | 65.53    | -0.30%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_pt_any_score                  | 86.86     | 85.84    | -1.17%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_pt_gtfs_any_score             | —         | —        | —       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pop_pct_access_500m_pt_gtfs_freq_20_score         | —         | —        | —       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pop_pct_access_500m_pt_gtfs_freq_30_score         | —         | —        | —       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pop_pct_access_500m_pt_osm_any_score              | 86.86     | 85.84    | -1.17%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_public_open_space_any_score   | 86.63     | 83.33    | -3.80%  | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| pop_pct_access_500m_public_open_space_large_score | 46.53     | 41.45    | -10.92% | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| pop_walkability                                   | 0.86      | 1.058    | +22.98% | composite of the two densities and daily living, so it inherits PR6-PR10; a z-sum also amplifies component shifts                     |
| urban_sample_point_count                          | 1.335e+05 | 1.01e+05 | -24.33% | PR7 junction dedup (coincident sample points at a junction collapse to one) — this is a change to the SUPPORT, not to anyone's access |

### Grid grain — range and cell count

| indicator                                     | v0 range          | v1 range          | cells         | attributed to                                                                                                                         |
|-----------------------------------------------|-------------------|-------------------|---------------|---------------------------------------------------------------------------------------------------------------------------------------|
| grid_sample_point_count                       | 0 … 175           | 0 … 105           | 28305 → 28305 | PR7 junction dedup (coincident sample points at a junction collapse to one) — this is a change to the SUPPORT, not to anyone's access |
| local_daily_living                            | 0 … 3             | 0 … 3             | 10483 → 10483 | sum of three access components, so it inherits PR6/PR8/PR9                                                                            |
| local_nh_intersection_density                 | 5.345 … 251.9     | 5.345 … 252.1     | 10483 → 10483 | PR7 component retention + edge-intersection truncation + junction dedup — all three change which nodes and edges exist                |
| local_nh_population_density                   | 4.737 … 1.182e+04 | 4.751 … 1.182e+04 | 10483 → 10483 | **UNATTRIBUTED — needs a hand check**                                                                                                 |
| local_walkability                             | -7.86 … 5.49      | -7.535 … 5.688    | 10483 → 10483 | composite of the two densities and daily living, so it inherits PR6-PR10; a z-sum also amplifies component shifts                     |
| pct_access_500m_convenience_score             | 0 … 100           | 0 … 100           | 28305 → 28305 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_fresh_food_market_score       | 0 … 100           | 0 … 100           | 28305 → 28305 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_pt_any_score                  | 0 … 100           | 0 … 100           | 28305 → 28305 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_pt_gtfs_any_score             | — … —             | — … —             | 0 → 0         | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pct_access_500m_pt_gtfs_freq_20_score         | — … —             | — … —             | 0 → 0         | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pct_access_500m_pt_gtfs_freq_30_score         | — … —             | — … —             | 0 → 0         | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pct_access_500m_pt_osm_any_score              | 0 … 100           | 0 … 100           | 28305 → 28305 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_public_open_space_any_score   | 0 … 100           | 0 … 100           | 28305 → 28305 | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| pct_access_500m_public_open_space_large_score | 0 … 100           | 0 … 100           | 28305 → 28305 | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |

Bit-identical under both methodologies (6): `intersection_count`, `intersections_per_sqkm`, `pop_per_sqkm`, `population_per_sqkm`, `region_area_sqkm`, `region_population`

## monaco/baseline

### Region grain — the published city figures

| indicator                                         | v0        | v1        | change  | attributed to                                                                                                                         |
|---------------------------------------------------|-----------|-----------|---------|---------------------------------------------------------------------------------------------------------------------------------------|
| pop_daily_living                                  | 2.777     | 2.758     | -0.69%  | sum of three access components, so it inherits PR6/PR8/PR9                                                                            |
| pop_nh_intersection_density                       | 192.1     | 192.1     | -0.01%  | PR7 component retention + edge-intersection truncation + junction dedup — all three change which nodes and edges exist                |
| pop_nh_pop_density                                | 1.428e+04 | 1.428e+04 | -0.04%  | PR7 component retention + edge-intersection truncation (network shape) reaching a different set of cells                              |
| pop_pct_access_500m_convenience_score             | 89.2      | 88.8      | -0.45%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_fresh_food_market_score       | 82.38     | 83.85     | +1.78%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_pt_any_score                  | 99.8      | 98.14     | -1.67%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_pt_gtfs_any_score             | —         | —         | —       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pop_pct_access_500m_pt_gtfs_freq_20_score         | —         | —         | —       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pop_pct_access_500m_pt_gtfs_freq_30_score         | —         | —         | —       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pop_pct_access_500m_pt_osm_any_score              | 99.8      | 98.14     | -1.67%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_public_open_space_any_score   | 99.48     | 97.22     | -2.27%  | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| pop_pct_access_500m_public_open_space_large_score | 48.81     | 23.89     | -51.06% | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| pop_walkability                                   | 0.4138    | 0.4353    | +5.19%  | composite of the two densities and daily living, so it inherits PR6-PR10; a z-sum also amplifies component shifts                     |
| urban_sample_point_count                          | 6575      | 4593      | -30.14% | PR7 junction dedup (coincident sample points at a junction collapse to one) — this is a change to the SUPPORT, not to anyone's access |

### Grid grain — range and cell count

| indicator                                     | v0 range         | v1 range         | cells       | attributed to                                                                                                                         |
|-----------------------------------------------|------------------|------------------|-------------|---------------------------------------------------------------------------------------------------------------------------------------|
| grid_sample_point_count                       | 0 … 92           | 0 … 51           | 8337 → 8337 | PR7 junction dedup (coincident sample points at a junction collapse to one) — this is a change to the SUPPORT, not to anyone's access |
| local_daily_living                            | 0.2 … 3          | 0.25 … 3         | 254 → 254   | sum of three access components, so it inherits PR6/PR8/PR9                                                                            |
| local_nh_intersection_density                 | 152.3 … 213.9    | 152.4 … 213.6    | 254 → 254   | PR7 component retention + edge-intersection truncation + junction dedup — all three change which nodes and edges exist                |
| local_nh_population_density                   | 3803 … 1.713e+04 | 3803 … 1.703e+04 | 254 → 254   | **UNATTRIBUTED — needs a hand check**                                                                                                 |
| local_walkability                             | -10.95 … 2.939   | -10.69 … 2.971   | 254 → 254   | composite of the two densities and daily living, so it inherits PR6-PR10; a z-sum also amplifies component shifts                     |
| pct_access_500m_convenience_score             | 0 … 100          | 0 … 100          | 8337 → 8337 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_fresh_food_market_score       | 0 … 100          | 0 … 100          | 8337 → 8337 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_pt_any_score                  | 0 … 100          | 0 … 100          | 8337 → 8337 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_pt_gtfs_any_score             | — … —            | — … —            | 0 → 0       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pct_access_500m_pt_gtfs_freq_20_score         | — … —            | — … —            | 0 → 0       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pct_access_500m_pt_gtfs_freq_30_score         | — … —            | — … —            | 0 → 0       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pct_access_500m_pt_osm_any_score              | 0 … 100          | 0 … 100          | 8337 → 8337 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_public_open_space_any_score   | 0 … 100          | 0 … 100          | 8337 → 8337 | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| pct_access_500m_public_open_space_large_score | 0 … 100          | 0 … 100          | 8337 → 8337 | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |

Bit-identical under both methodologies (6): `intersection_count`, `intersections_per_sqkm`, `pop_per_sqkm`, `population_per_sqkm`, `region_area_sqkm`, `region_population`

## nicosia/baseline

### Region grain — the published city figures

| indicator                                         | v0        | v1        | change  | attributed to                                                                                                                         |
|---------------------------------------------------|-----------|-----------|---------|---------------------------------------------------------------------------------------------------------------------------------------|
| pop_daily_living                                  | 2.554     | 2.527     | -1.05%  | sum of three access components, so it inherits PR6/PR8/PR9                                                                            |
| pop_nh_intersection_density                       | 196.7     | 196.7     | -0.00%  | PR7 component retention + edge-intersection truncation + junction dedup — all three change which nodes and edges exist                |
| pop_nh_pop_density                                | 4150      | 4150      | +0.01%  | PR7 component retention + edge-intersection truncation (network shape) reaching a different set of cells                              |
| pop_pct_access_500m_convenience_score             | 78.83     | 78.97     | +0.18%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_fresh_food_market_score       | 76.48     | 76.9      | +0.55%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_pt_any_score                  | 93.26     | 93.14     | -0.13%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_pt_gtfs_any_score             | —         | —         | —       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pop_pct_access_500m_pt_gtfs_freq_20_score         | —         | —         | —       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pop_pct_access_500m_pt_gtfs_freq_30_score         | —         | —         | —       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pop_pct_access_500m_pt_osm_any_score              | 93.26     | 93.14     | -0.13%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_public_open_space_any_score   | 77.52     | 76.65     | -1.13%  | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| pop_pct_access_500m_public_open_space_large_score | 33.87     | 32.31     | -4.61%  | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| pop_walkability                                   | 0.5557    | 0.6855    | +23.35% | composite of the two densities and daily living, so it inherits PR6-PR10; a z-sum also amplifies component shifts                     |
| urban_sample_point_count                          | 1.695e+04 | 1.354e+04 | -20.12% | PR7 junction dedup (coincident sample points at a junction collapse to one) — this is a change to the SUPPORT, not to anyone's access |

### Grid grain — range and cell count

| indicator                                     | v0 range       | v1 range      | cells       | attributed to                                                                                                                         |
|-----------------------------------------------|----------------|---------------|-------------|---------------------------------------------------------------------------------------------------------------------------------------|
| grid_sample_point_count                       | 0 … 83         | 0 … 53        | 2224 → 2224 | PR7 junction dedup (coincident sample points at a junction collapse to one) — this is a change to the SUPPORT, not to anyone's access |
| local_daily_living                            | 0 … 3          | 0 … 3         | 1555 → 1555 | sum of three access components, so it inherits PR6/PR8/PR9                                                                            |
| local_nh_intersection_density                 | 88.15 … 274    | 88.15 … 274   | 1555 → 1555 | PR7 component retention + edge-intersection truncation + junction dedup — all three change which nodes and edges exist                |
| local_nh_population_density                   | 1.71 … 6601    | 1.71 … 6601   | 1555 → 1555 | **UNATTRIBUTED — needs a hand check**                                                                                                 |
| local_walkability                             | -8.612 … 3.887 | -8.27 … 4.001 | 1555 → 1555 | composite of the two densities and daily living, so it inherits PR6-PR10; a z-sum also amplifies component shifts                     |
| pct_access_500m_convenience_score             | 0 … 100        | 0 … 100       | 2224 → 2224 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_fresh_food_market_score       | 0 … 100        | 0 … 100       | 2224 → 2224 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_pt_any_score                  | 0 … 100        | 0 … 100       | 2224 → 2224 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_pt_gtfs_any_score             | — … —          | — … —         | 0 → 0       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pct_access_500m_pt_gtfs_freq_20_score         | — … —          | — … —         | 0 → 0       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pct_access_500m_pt_gtfs_freq_30_score         | — … —          | — … —         | 0 → 0       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pct_access_500m_pt_osm_any_score              | 0 … 100        | 0 … 100       | 2224 → 2224 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_public_open_space_any_score   | 0 … 100        | 0 … 100       | 2224 → 2224 | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| pct_access_500m_public_open_space_large_score | 0 … 100        | 0 … 100       | 2224 → 2224 | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |

Bit-identical under both methodologies (6): `intersection_count`, `intersections_per_sqkm`, `pop_per_sqkm`, `population_per_sqkm`, `region_area_sqkm`, `region_population`

## podgorica/baseline

### Region grain — the published city figures

| indicator                                         | v0        | v1       | change  | attributed to                                                                                                                         |
|---------------------------------------------------|-----------|----------|---------|---------------------------------------------------------------------------------------------------------------------------------------|
| pop_daily_living                                  | 2.178     | 2.155    | -1.05%  | sum of three access components, so it inherits PR6/PR8/PR9                                                                            |
| pop_nh_intersection_density                       | 153.1     | 153.2    | +0.01%  | PR7 component retention + edge-intersection truncation + junction dedup — all three change which nodes and edges exist                |
| pop_nh_pop_density                                | 6231      | 6232     | +0.01%  | PR7 component retention + edge-intersection truncation (network shape) reaching a different set of cells                              |
| pop_pct_access_500m_convenience_score             | 51.99     | 52.29    | +0.58%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_fresh_food_market_score       | 75.24     | 74.55    | -0.93%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_pt_any_score                  | 77.68     | 77.34    | -0.44%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_pt_gtfs_any_score             | —         | —        | —       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pop_pct_access_500m_pt_gtfs_freq_20_score         | —         | —        | —       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pop_pct_access_500m_pt_gtfs_freq_30_score         | —         | —        | —       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pop_pct_access_500m_pt_osm_any_score              | 77.68     | 77.34    | -0.44%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_public_open_space_any_score   | 47.03     | 44.77    | -4.81%  | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| pop_pct_access_500m_public_open_space_large_score | 28.99     | 25.4     | -12.41% | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| pop_walkability                                   | 0.7918    | 0.9516   | +20.18% | composite of the two densities and daily living, so it inherits PR6-PR10; a z-sum also amplifies component shifts                     |
| urban_sample_point_count                          | 4.217e+04 | 3.44e+04 | -18.42% | PR7 junction dedup (coincident sample points at a junction collapse to one) — this is a change to the SUPPORT, not to anyone's access |

### Grid grain — range and cell count

| indicator                                     | v0 range          | v1 range          | cells         | attributed to                                                                                                                         |
|-----------------------------------------------|-------------------|-------------------|---------------|---------------------------------------------------------------------------------------------------------------------------------------|
| grid_sample_point_count                       | 0 … 88            | 0 … 55            | 10105 → 10105 | PR7 junction dedup (coincident sample points at a junction collapse to one) — this is a change to the SUPPORT, not to anyone's access |
| local_daily_living                            | 0 … 3             | 0 … 3             | 4561 → 4561   | sum of three access components, so it inherits PR6/PR8/PR9                                                                            |
| local_nh_intersection_density                 | 0.681 … 210.8     | 0.681 … 210.8     | 4561 → 4561   | PR7 component retention + edge-intersection truncation + junction dedup — all three change which nodes and edges exist                |
| local_nh_population_density                   | 2.434 … 1.129e+04 | 2.434 … 1.126e+04 | 4561 → 4561   | **UNATTRIBUTED — needs a hand check**                                                                                                 |
| local_walkability                             | -7.983 … 4.191    | -7.774 … 4.358    | 4561 → 4561   | composite of the two densities and daily living, so it inherits PR6-PR10; a z-sum also amplifies component shifts                     |
| pct_access_500m_convenience_score             | 0 … 100           | 0 … 100           | 10105 → 10105 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_fresh_food_market_score       | 0 … 100           | 0 … 100           | 10105 → 10105 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_pt_any_score                  | 0 … 100           | 0 … 100           | 10105 → 10105 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_pt_gtfs_any_score             | — … —             | — … —             | 0 → 0         | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pct_access_500m_pt_gtfs_freq_20_score         | — … —             | — … —             | 0 → 0         | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pct_access_500m_pt_gtfs_freq_30_score         | — … —             | — … —             | 0 → 0         | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pct_access_500m_pt_osm_any_score              | 0 … 100           | 0 … 100           | 10105 → 10105 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_public_open_space_any_score   | 0 … 100           | 0 … 100           | 10105 → 10105 | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| pct_access_500m_public_open_space_large_score | 0 … 100           | 0 … 100           | 10105 → 10105 | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |

Bit-identical under both methodologies (6): `intersection_count`, `intersections_per_sqkm`, `pop_per_sqkm`, `population_per_sqkm`, `region_area_sqkm`, `region_population`

## port-louis/baseline

### Region grain — the published city figures

| indicator                                         | v0        | v1        | change  | attributed to                                                                                                                         |
|---------------------------------------------------|-----------|-----------|---------|---------------------------------------------------------------------------------------------------------------------------------------|
| pop_daily_living                                  | 1.592     | 1.567     | -1.56%  | sum of three access components, so it inherits PR6/PR8/PR9                                                                            |
| pop_nh_intersection_density                       | 165.9     | 165.9     | -0.01%  | PR7 component retention + edge-intersection truncation + junction dedup — all three change which nodes and edges exist                |
| pop_nh_pop_density                                | 8224      | 8224      | -0.01%  | PR7 component retention + edge-intersection truncation (network shape) reaching a different set of cells                              |
| pop_pct_access_500m_convenience_score             | 56.05     | 55.76     | -0.52%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_fresh_food_market_score       | 50.13     | 49.52     | -1.21%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_pt_any_score                  | 42.78     | 43.72     | +2.19%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_pt_gtfs_any_score             | —         | —         | —       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pop_pct_access_500m_pt_gtfs_freq_20_score         | —         | —         | —       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pop_pct_access_500m_pt_gtfs_freq_30_score         | —         | —         | —       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pop_pct_access_500m_pt_osm_any_score              | 42.78     | 43.72     | +2.19%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_public_open_space_any_score   | 36.1      | 35.9      | -0.56%  | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| pop_pct_access_500m_public_open_space_large_score | 1.292     | 0.9283    | -28.14% | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| pop_walkability                                   | 0.6414    | 0.7065    | +10.15% | composite of the two densities and daily living, so it inherits PR6-PR10; a z-sum also amplifies component shifts                     |
| urban_sample_point_count                          | 1.497e+04 | 1.278e+04 | -14.63% | PR7 junction dedup (coincident sample points at a junction collapse to one) — this is a change to the SUPPORT, not to anyone's access |

### Grid grain — range and cell count

| indicator                                     | v0 range          | v1 range          | cells       | attributed to                                                                                                                         |
|-----------------------------------------------|-------------------|-------------------|-------------|---------------------------------------------------------------------------------------------------------------------------------------|
| grid_sample_point_count                       | 0 … 43            | 0 … 32            | 4344 → 4344 | PR7 junction dedup (coincident sample points at a junction collapse to one) — this is a change to the SUPPORT, not to anyone's access |
| local_daily_living                            | 0 … 3             | 0 … 3             | 1906 → 1906 | sum of three access components, so it inherits PR6/PR8/PR9                                                                            |
| local_nh_intersection_density                 | 62.39 … 253.4     | 62.39 … 253       | 1906 → 1906 | PR7 component retention + edge-intersection truncation + junction dedup — all three change which nodes and edges exist                |
| local_nh_population_density                   | 12.68 … 1.335e+04 | 12.68 … 1.335e+04 | 1906 → 1906 | **UNATTRIBUTED — needs a hand check**                                                                                                 |
| local_walkability                             | -5.699 … 4.823    | -5.616 … 4.913    | 1906 → 1906 | composite of the two densities and daily living, so it inherits PR6-PR10; a z-sum also amplifies component shifts                     |
| pct_access_500m_convenience_score             | 0 … 100           | 0 … 100           | 4344 → 4344 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_fresh_food_market_score       | 0 … 100           | 0 … 100           | 4344 → 4344 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_pt_any_score                  | 0 … 100           | 0 … 100           | 4344 → 4344 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_pt_gtfs_any_score             | — … —             | — … —             | 0 → 0       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pct_access_500m_pt_gtfs_freq_20_score         | — … —             | — … —             | 0 → 0       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pct_access_500m_pt_gtfs_freq_30_score         | — … —             | — … —             | 0 → 0       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pct_access_500m_pt_osm_any_score              | 0 … 100           | 0 … 100           | 4344 → 4344 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_public_open_space_any_score   | 0 … 100           | 0 … 100           | 4344 → 4344 | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| pct_access_500m_public_open_space_large_score | 0 … 100           | 0 … 100           | 4344 → 4344 | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |

Bit-identical under both methodologies (6): `intersection_count`, `intersections_per_sqkm`, `pop_per_sqkm`, `population_per_sqkm`, `region_area_sqkm`, `region_population`

## reykjavik/baseline

### Region grain — the published city figures

| indicator                                         | v0        | v1        | change  | attributed to                                                                                                                         |
|---------------------------------------------------|-----------|-----------|---------|---------------------------------------------------------------------------------------------------------------------------------------|
| pop_daily_living                                  | 1.977     | 1.948     | -1.46%  | sum of three access components, so it inherits PR6/PR8/PR9                                                                            |
| pop_nh_intersection_density                       | 208.7     | 208.7     | -0.00%  | PR7 component retention + edge-intersection truncation + junction dedup — all three change which nodes and edges exist                |
| pop_nh_pop_density                                | 3555      | 3556      | +0.01%  | PR7 component retention + edge-intersection truncation (network shape) reaching a different set of cells                              |
| pop_pct_access_500m_convenience_score             | 50.05     | 50.47     | +0.85%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_fresh_food_market_score       | 46.49     | 46.8      | +0.67%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_pt_any_score                  | 92.19     | 92.38     | +0.20%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_pt_gtfs_any_score             | —         | —         | —       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pop_pct_access_500m_pt_gtfs_freq_20_score         | —         | —         | —       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pop_pct_access_500m_pt_gtfs_freq_30_score         | —         | —         | —       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pop_pct_access_500m_pt_osm_any_score              | 92.19     | 92.38     | +0.20%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_public_open_space_any_score   | 91.93     | 91.52     | -0.45%  | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| pop_pct_access_500m_public_open_space_large_score | 29.65     | 27.99     | -5.61%  | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| pop_walkability                                   | 0.6623    | 0.7498    | +13.20% | composite of the two densities and daily living, so it inherits PR6-PR10; a z-sum also amplifies component shifts                     |
| urban_sample_point_count                          | 7.011e+04 | 5.265e+04 | -24.91% | PR7 junction dedup (coincident sample points at a junction collapse to one) — this is a change to the SUPPORT, not to anyone's access |

### Grid grain — range and cell count

| indicator                                     | v0 range       | v1 range       | cells         | attributed to                                                                                                                         |
|-----------------------------------------------|----------------|----------------|---------------|---------------------------------------------------------------------------------------------------------------------------------------|
| grid_sample_point_count                       | 0 … 111        | 0 … 64         | 25757 → 25757 | PR7 junction dedup (coincident sample points at a junction collapse to one) — this is a change to the SUPPORT, not to anyone's access |
| local_daily_living                            | 0 … 3          | 0 … 3          | 4299 → 4299   | sum of three access components, so it inherits PR6/PR8/PR9                                                                            |
| local_nh_intersection_density                 | 0.7384 … 274.8 | 0.7384 … 274.8 | 4299 → 4299   | PR7 component retention + edge-intersection truncation + junction dedup — all three change which nodes and edges exist                |
| local_nh_population_density                   | 0 … 5615       | 0 … 5615       | 4299 → 4299   | **UNATTRIBUTED — needs a hand check**                                                                                                 |
| local_walkability                             | -11.58 … 4.748 | -11.25 … 4.802 | 4299 → 4299   | composite of the two densities and daily living, so it inherits PR6-PR10; a z-sum also amplifies component shifts                     |
| pct_access_500m_convenience_score             | 0 … 100        | 0 … 100        | 25757 → 25757 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_fresh_food_market_score       | 0 … 100        | 0 … 100        | 25757 → 25757 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_pt_any_score                  | 0 … 100        | 0 … 100        | 25757 → 25757 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_pt_gtfs_any_score             | — … —          | — … —          | 0 → 0         | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pct_access_500m_pt_gtfs_freq_20_score         | — … —          | — … —          | 0 → 0         | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pct_access_500m_pt_gtfs_freq_30_score         | — … —          | — … —          | 0 → 0         | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pct_access_500m_pt_osm_any_score              | 0 … 100        | 0 … 100        | 25757 → 25757 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_public_open_space_any_score   | 0 … 100        | 0 … 100        | 25757 → 25757 | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| pct_access_500m_public_open_space_large_score | 0 … 100        | 0 … 100        | 25757 → 25757 | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |

Bit-identical under both methodologies (6): `intersection_count`, `intersections_per_sqkm`, `pop_per_sqkm`, `population_per_sqkm`, `region_area_sqkm`, `region_population`

## vaduz/baseline

### Region grain — the published city figures

| indicator                                         | v0    | v1     | change  | attributed to                                                                                                                         |
|---------------------------------------------------|-------|--------|---------|---------------------------------------------------------------------------------------------------------------------------------------|
| intersection_count                                | 620   | 647    | +4.35%  | **UNATTRIBUTED — needs a hand check**                                                                                                 |
| intersections_per_sqkm                            | 35.81 | 37.37  | +4.35%  | **UNATTRIBUTED — needs a hand check**                                                                                                 |
| pop_daily_living                                  | 1.818 | 1.778  | -2.20%  | sum of three access components, so it inherits PR6/PR8/PR9                                                                            |
| pop_nh_intersection_density                       | 162.1 | 161.8  | -0.21%  | PR7 component retention + edge-intersection truncation + junction dedup — all three change which nodes and edges exist                |
| pop_nh_pop_density                                | 1614  | 1603   | -0.70%  | PR7 component retention + edge-intersection truncation (network shape) reaching a different set of cells                              |
| pop_pct_access_500m_convenience_score             | 35.8  | 36.47  | +1.87%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_fresh_food_market_score       | 42.21 | 42.86  | +1.53%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_pt_any_score                  | 91.26 | 89.33  | -2.12%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_pt_gtfs_any_score             | —     | —      | —       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pop_pct_access_500m_pt_gtfs_freq_20_score         | —     | —      | —       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pop_pct_access_500m_pt_gtfs_freq_30_score         | —     | —      | —       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pop_pct_access_500m_pt_osm_any_score              | 91.26 | 89.33  | -2.12%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_public_open_space_any_score   | 89.7  | 87.08  | -2.92%  | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| pop_pct_access_500m_public_open_space_large_score | 80    | 69.83  | -12.71% | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| pop_walkability                                   | 0.626 | 0.8198 | +30.95% | composite of the two densities and daily living, so it inherits PR6-PR10; a z-sum also amplifies component shifts                     |
| urban_sample_point_count                          | 6357  | 4956   | -22.04% | PR7 junction dedup (coincident sample points at a junction collapse to one) — this is a change to the SUPPORT, not to anyone's access |

### Grid grain — range and cell count

| indicator                                     | v0 range       | v1 range       | cells       | attributed to                                                                                                                         |
|-----------------------------------------------|----------------|----------------|-------------|---------------------------------------------------------------------------------------------------------------------------------------|
| grid_sample_point_count                       | 0 … 65         | 0 … 45         | 1982 → 1982 | PR7 junction dedup (coincident sample points at a junction collapse to one) — this is a change to the SUPPORT, not to anyone's access |
| local_daily_living                            | 0 … 3          | 0 … 3          | 483 → 509   | sum of three access components, so it inherits PR6/PR8/PR9                                                                            |
| local_nh_intersection_density                 | 87.81 … 182.8  | 87.81 … 182.8  | 483 → 509   | PR7 component retention + edge-intersection truncation + junction dedup — all three change which nodes and edges exist                |
| local_nh_population_density                   | 45.11 … 2132   | 25.29 … 2133   | 483 → 509   | **UNATTRIBUTED — needs a hand check**                                                                                                 |
| local_walkability                             | -11.62 … 4.292 | -10.06 … 4.103 | 483 → 509   | composite of the two densities and daily living, so it inherits PR6-PR10; a z-sum also amplifies component shifts                     |
| pct_access_500m_convenience_score             | 0 … 100        | 0 … 100        | 1982 → 1982 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_fresh_food_market_score       | 0 … 100        | 0 … 100        | 1982 → 1982 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_pt_any_score                  | 0 … 100        | 0 … 100        | 1982 → 1982 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_pt_gtfs_any_score             | — … —          | — … —          | 0 → 0       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pct_access_500m_pt_gtfs_freq_20_score         | — … —          | — … —          | 0 → 0       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pct_access_500m_pt_gtfs_freq_30_score         | — … —          | — … —          | 0 → 0       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pct_access_500m_pt_osm_any_score              | 0 … 100        | 0 … 100        | 1982 → 1982 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_public_open_space_any_score   | 0 … 100        | 0 … 100        | 1982 → 1982 | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| pct_access_500m_public_open_space_large_score | 0 … 100        | 0 … 100        | 1982 → 1982 | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |

Bit-identical under both methodologies (4): `pop_per_sqkm`, `population_per_sqkm`, `region_area_sqkm`, `region_population`

## valletta/baseline

### Region grain — the published city figures

| indicator                                         | v0       | v1       | change  | attributed to                                                                                                                         |
|---------------------------------------------------|----------|----------|---------|---------------------------------------------------------------------------------------------------------------------------------------|
| pop_daily_living                                  | 2.936    | 2.93     | -0.19%  | sum of three access components, so it inherits PR6/PR8/PR9                                                                            |
| pop_nh_intersection_density                       | 227.2    | 227.1    | -0.01%  | PR7 component retention + edge-intersection truncation + junction dedup — all three change which nodes and edges exist                |
| pop_nh_pop_density                                | 6702     | 6705     | +0.04%  | PR7 component retention + edge-intersection truncation (network shape) reaching a different set of cells                              |
| pop_pct_access_500m_convenience_score             | 95.98    | 97.83    | +1.92%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_fresh_food_market_score       | 94.26    | 95.14    | +0.93%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_pt_any_score                  | 99.95    | 99.68    | -0.28%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_pt_gtfs_any_score             | —        | —        | —       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pop_pct_access_500m_pt_gtfs_freq_20_score         | —        | —        | —       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pop_pct_access_500m_pt_gtfs_freq_30_score         | —        | —        | —       | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pop_pct_access_500m_pt_osm_any_score              | 99.95    | 99.68    | -0.28%  | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pop_pct_access_500m_public_open_space_any_score   | 98.61    | 98.08    | -0.54%  | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| pop_pct_access_500m_public_open_space_large_score | 93.56    | 93.87    | +0.33%  | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| pop_walkability                                   | -0.06309 | -0.03758 | +40.43% | composite of the two densities and daily living, so it inherits PR6-PR10; a z-sum also amplifies component shifts                     |
| urban_sample_point_count                          | 1479     | 1133     | -23.39% | PR7 junction dedup (coincident sample points at a junction collapse to one) — this is a change to the SUPPORT, not to anyone's access |

### Grid grain — range and cell count

| indicator                                     | v0 range       | v1 range      | cells     | attributed to                                                                                                                         |
|-----------------------------------------------|----------------|---------------|-----------|---------------------------------------------------------------------------------------------------------------------------------------|
| grid_sample_point_count                       | 0 … 55         | 0 … 39        | 112 → 112 | PR7 junction dedup (coincident sample points at a junction collapse to one) — this is a change to the SUPPORT, not to anyone's access |
| local_daily_living                            | 0 … 3          | 0 … 3         | 101 → 101 | sum of three access components, so it inherits PR6/PR8/PR9                                                                            |
| local_nh_intersection_density                 | 213.6 … 242.8  | 213.6 … 242.8 | 101 → 101 | PR7 component retention + edge-intersection truncation + junction dedup — all three change which nodes and edges exist                |
| local_nh_population_density                   | 4945 … 7841    | 4945 … 7838   | 101 → 101 | **UNATTRIBUTED — needs a hand check**                                                                                                 |
| local_walkability                             | -7.448 … 2.113 | -6.64 … 2.129 | 101 → 101 | composite of the two densities and daily living, so it inherits PR6-PR10; a z-sum also amplifies component shifts                     |
| pct_access_500m_convenience_score             | 0 … 100        | 0 … 100       | 112 → 112 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_fresh_food_market_score       | 0 … 100        | 0 … 100       | 112 → 112 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_pt_any_score                  | 0 … 100        | 0 … 100       | 112 → 112 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_pt_gtfs_any_score             | — … —          | — … —         | 0 → 0     | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pct_access_500m_pt_gtfs_freq_20_score         | — … —          | — … —         | 0 → 0     | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pct_access_500m_pt_gtfs_freq_30_score         | — … —          | — … —         | 0 → 0     | PR8 GTFS service-coverage gate (a stop serving <80% of requested dates no longer counts) + PR6/PR7 distance changes                   |
| pct_access_500m_pt_osm_any_score              | 0 … 100        | 0 … 100       | 112 → 112 | PR10 all-origins grid support (every on-network sample point scores, aggregated to its covering cell) + PR6/PR7 distance changes      |
| pct_access_500m_public_open_space_any_score   | 0 … 100        | 0 … 100       | 112 → 112 | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |
| pct_access_500m_public_open_space_large_score | 0 … 100        | 0 … 100       | 112 → 112 | PR9 entrance-first destinations (network crossings define entrances; frontage sampled at 20 m) + PR6/PR7 distance changes             |

Bit-identical under both methodologies (6): `intersection_count`, `intersections_per_sqkm`, `pop_per_sqkm`, `population_per_sqkm`, `region_area_sqkm`, `region_population`
