import { describe, expect, it } from 'vitest';
import { getProjectReadiness, settingsGuideForConfigPath } from './readiness';
import type { ProjectDraftConfig } from '$lib/stores/project.svelte';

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

describe('project readiness', () => {
	it('marks a fresh created project as missing only Region', () => {
		const readiness = getProjectReadiness(baseConfig());
		expect(readiness.complete).toBe(false);
		expect(readiness.missingRequired.map((section) => section.slug)).toEqual(['region']);
		expect(readiness.missingRequired[0]).toMatchObject({
			marker: '*',
			severity: 'warning',
			guidanceTitle: 'Study area required',
			guidanceMessage: 'Define and update the study area before building the map.'
		});
		expect(readiness.firstMissingHref).toBe('/settings/region');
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
		expect(readiness.firstMissingHref).toBe('/explore');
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
		expect(getProjectReadiness(config).missingRequired).toHaveLength(0);
	});

	it('keeps empty GTFS optional but warns for incomplete configured feeds', () => {
		const config = baseConfig();
		expect(getProjectReadiness(config).warnings).toHaveLength(0);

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
		expect(readiness.warnings.map((section) => section.slug)).toEqual(['gtfs']);
		expect(readiness.warnings[0]).toMatchObject({
			marker: '•',
			guidanceTitle: 'Public transport needs attention'
		});
	});

	it('maps config paths to settings sections', () => {
		expect(settingsGuideForConfigPath('/sources/osm/params').href).toBe('/settings/osm');
		expect(settingsGuideForConfigPath('/sources/gtfs/0/params').href).toBe('/settings/gtfs');
		expect(settingsGuideForConfigPath('/region/bbox').href).toBe('/settings/region');
	});
});
