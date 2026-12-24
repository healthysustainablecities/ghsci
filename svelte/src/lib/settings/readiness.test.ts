import { describe, expect, it } from 'vitest';
import schema from '../../../../tests/fixtures/project_config_schema_baseline.json';
import {
	getProjectReadiness,
	settingsGuideForConfigPath,
	type ProjectReadiness
} from './readiness';
import { SECTION_LABEL } from './sections';
import type { ProjectDraftConfig } from '#lib/stores/project.svelte.js';

function baseConfig(): ProjectDraftConfig {
	return {
		name: 'Turin Mobility',
		codename: 'it_turin_mobility_2026_prj',
		description: '',
		target_year: 2026,
		country: { code: 'IT' },
		metric_crs: null,
		region: { kind: 'place', country_code: 'IT' },
		sources: {
			population: {
				loader: 'raster_grid_loader',
				preset: 'ghsl_ghs_pop_r2023a',
				params: { fetch: { provider: 'ghsl' } }
			},
			osm: {
				loader: 'osm_loader',
				preset: null,
				params: { osm_extract_source: 'Geofabrik' },
				metadata: {
					title: 'OpenStreetMap',
					attribution: 'OpenStreetMap contributors',
					license: 'ODbL',
					citations: ['OpenStreetMap']
				}
			}
		}
	};
}

function warnings(readiness: ProjectReadiness) {
	return readiness.sections.filter((section) => section.status === 'warning');
}

describe('project readiness', () => {
	it('marks a fresh created project as missing only Region', () => {
		const readiness = getProjectReadiness(baseConfig());
		expect(readiness.complete).toBe(false);
		expect(readiness.missingRequired.map((section) => section.slug)).toEqual(['region']);
		expect(readiness.missingRequired[0]).toMatchObject({
			severity: 'warning',
			guidanceTitle: 'Study area required',
			guidanceMessage: 'Define the study area before building the map.'
		});
		// Relative: readiness is a pure module and must not depend on which project
		// is open — the consumer prefixes with projectPath().
		expect(readiness.firstMissingHref).toBe('settings/region');
		expect(readiness.completedRequiredCount).toBe(3);
		expect(readiness.requiredCount).toBe(4);
	});

	it('marks a pinned place region as complete', () => {
		const config = baseConfig();
		config.region = {
			kind: 'place',
			query: 'Turin, Italy',
			country_code: 'IT',
			osm_type: 'relation',
			osm_id: 44880
		};
		const readiness = getProjectReadiness(config);
		expect(readiness.complete).toBe(true);
		expect(readiness.firstMissingHref).toBe('analysis');
	});

	it('requires bounds, files, WKT and GeoJSON to carry their region payload', () => {
		const config = baseConfig();
		config.region = { kind: 'bounds' };
		expect(getProjectReadiness(config).missingRequired.map((section) => section.slug)).toContain(
			'region'
		);

		config.region = { kind: 'bounds', bbox: [7.5, 45, 7.8, 45.2] };
		expect(getProjectReadiness(config).missingRequired).toHaveLength(0);

		config.region = { kind: 'file' };
		expect(getProjectReadiness(config).missingRequired.map((section) => section.slug)).toContain(
			'region'
		);
		config.region = { kind: 'file', path: '/uploads/region.gpkg' };
		expect(getProjectReadiness(config).missingRequired).toHaveLength(0);

		config.region = { kind: 'wkt' };
		expect(getProjectReadiness(config).missingRequired.map((section) => section.slug)).toContain(
			'region'
		);
		config.region = { kind: 'wkt', wkt: 'POLYGON((0 0,1 0,1 1,0 1,0 0))' };
		expect(getProjectReadiness(config).missingRequired).toHaveLength(0);

		config.region = { kind: 'geojson' };
		expect(getProjectReadiness(config).missingRequired.map((section) => section.slug)).toContain(
			'region'
		);
		config.region = { kind: 'geojson', geojson: { type: 'Point', coordinates: [7.6, 45.1] } };
		expect(getProjectReadiness(config).missingRequired.map((section) => section.slug)).toContain(
			'region'
		);
		config.region = {
			kind: 'geojson',
			geojson: {
				type: 'Polygon',
				coordinates: [
					[
						[7.6, 45.0],
						[7.7, 45.0],
						[7.7, 45.1],
						[7.6, 45.1],
						[7.6, 45.0]
					]
				]
			}
		};
		expect(getProjectReadiness(config).missingRequired).toHaveLength(0);
	});

	it('keeps empty GTFS optional but warns for incomplete configured feeds', () => {
		const config = baseConfig();
		expect(warnings(getProjectReadiness(config))).toHaveLength(0);

		config.sources.gtfs = [
			{
				loader: 'gtfs_loader',
				preset: null,
				params: { representative_date: '20260618' },
				metadata: {
					title: 'Transit',
					attribution: 'Transit',
					license: 'custom',
					citations: ['Transit']
				}
			}
		];
		const readiness = getProjectReadiness(config);
		expect(readiness.missingRequired.map((section) => section.slug)).toEqual(['region']);
		expect(warnings(readiness).map((section) => section.slug)).toEqual(['gtfs']);
		expect(warnings(readiness)[0]).toMatchObject({
			guidanceTitle: 'Public transport needs attention'
		});
	});

	// The explicit band is a regression: the check was a bare `typeof === 'string'`,
	// so an OBJECT read as unset and flagged every feed that used one.
	it.each([
		[
			'an explicit {start,end} window',
			{
				source_path: '/feeds/guaguas.zip',
				representative_date: '20260618',
				time_window: { start: '06:30:00', end: '20:00:00' }
			}
		],
		[
			'no time_window: the backend defaults it',
			{ source_path: '/feeds/a.zip', representative_date: '20260618' }
		],
		[
			'no stated days: they are picked at apply',
			{ fetch: { provider: 'mobilitydatabase', feed_id: 'mdb-2666' } }
		]
	])('a timetable is complete with %s', (_, params) => {
		const config = baseConfig();
		config.sources.gtfs = [
			{
				loader: 'gtfs_loader',
				preset: null,
				params,
				metadata: {
					title: 'Transit',
					attribution: 'Transit',
					license: 'custom',
					citations: ['Transit']
				}
			}
		];
		expect(warnings(getProjectReadiness(config)).map((section) => section.slug)).not.toContain(
			'gtfs'
		);
	});

	it('an uploaded-raster population source with no file attached is not ready', () => {
		// The upload preset carries provenance only; without a file there is nothing to
		// read at apply, and the sidebar must not say "ready" while Run 422s.
		const config = baseConfig();
		config.region = { kind: 'bounds', bbox: [7.6, 45.0, 7.7, 45.1] };
		config.sources.population = {
			loader: 'raster_grid_loader',
			preset: 'ghs_pop_2023a',
			params: {}
		};
		const readiness = getProjectReadiness(config);
		expect(readiness.missingRequired.map((section) => section.slug)).toEqual(['population']);
		expect(readiness.missingRequired[0].message).toBe(
			'Choose a population source, or upload a raster.'
		);

		config.sources.population = {
			loader: 'raster_grid_loader',
			preset: 'ghs_pop_2023a',
			params: { source_path: 'uploads/turin.tif' }
		};
		expect(getProjectReadiness(config).missingRequired).toEqual([]);
	});

	it('orders missingRequired by the setup sequence', () => {
		// Load-bearing ordering, not incidental: `missingRequired[0]` IS "what next"
		// for the Overview CTA, the settings footer and the Analysis block banner.
		// Reorder `baseSections` and all three silently start pointing elsewhere.
		const config = baseConfig();
		config.country = null;
		config.sources.population = { loader: '', preset: null, params: {} };
		const readiness = getProjectReadiness(config);
		expect(readiness.missingRequired.map((section) => section.slug)).toEqual([
			'general',
			'region',
			'population'
		]);
	});

	it('maps config paths to settings sections', () => {
		expect(settingsGuideForConfigPath('/sources/osm/params').href).toBe('settings/osm');
		expect(settingsGuideForConfigPath('/sources/gtfs/0/params').href).toBe('settings/gtfs');
		expect(settingsGuideForConfigPath('/region/bbox').href).toBe('settings/region');
		expect(settingsGuideForConfigPath('/metric_crs').href).toBe('settings/region');
		expect(settingsGuideForConfigPath('/methodology').href).toBe('settings/aggregation');
		expect(settingsGuideForConfigPath('/open_space/threshold').href).toBe('settings/open-space');
		expect(settingsGuideForConfigPath('/green_space/method').href).toBe('settings/green-space');
		expect(settingsGuideForConfigPath('/urban_heat/year').href).toBe('settings/urban-heat');
		expect(settingsGuideForConfigPath('/custom_areas/path').href).toBe('settings/aggregation');
		expect(settingsGuideForConfigPath('/population/round_value').href).toBe('settings/population');
		expect(settingsGuideForConfigPath('/sample_points/interval_m').href).toBe('settings/network');
		expect(settingsGuideForConfigPath('/documentation/authors').href).toBe('settings/report');
		expect(settingsGuideForConfigPath('/codename').href).toBe('settings/general');
		expect(settingsGuideForConfigPath('/reporting/languages').href).toBe('settings/report');
		expect(settingsGuideForConfigPath('/access_scores/search_limit_m').href).toBe(
			'settings/indicators'
		);
		expect(settingsGuideForConfigPath('/default_source_crs').href).toBe('settings/region');
		expect(settingsGuideForConfigPath('/poi/who_destinations_path').href).toBe(
			'settings/indicators'
		);
	});

	it('covers every top-level ProjectConfig schema property with a valid settings section', () => {
		const validSlugs = new Set(Object.keys(SECTION_LABEL));
		for (const key of Object.keys(schema.properties)) {
			const guide = settingsGuideForConfigPath(`/${key}`);
			expect(validSlugs.has(guide.slug), `${key} mapped to unknown slug ${guide.slug}`).toBe(true);
			expect(guide.label, `${key} fell back to raw key label`).not.toBe(key);
		}
	});
});
