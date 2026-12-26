import { describe, expect, it } from 'vitest';
import { loaderGroup, unchangedStep } from './workflowModel';

describe('the stage of a data-preparation step', () => {
	it('gets what comes from outside the app', () => {
		for (const ref of [
			'derived.region.derive',
			'derived.custom_areas.derive',
			'OpenStreetMap.osm.download',
			'derived.raster_grid.download',
			'derived.gtfs.download',
			'derived.ndvi_year.derive',
			'derived.landsat_hot_season.derive',
			'derived.s2_hot_season.derive'
		])
			expect([ref, loaderGroup(ref)]).toEqual([ref, 'get']);
	});

	it('builds the rest, the step that reads a download included', () => {
		for (const ref of [
			'OpenStreetMap.osm.raw_fetch|standardize_to_geoparquet',
			'derived.raster_grid.derive',
			'derived.gtfs.derive',
			'derived.network.derive',
			'derived.sample_points.derive',
			'derived.poi.derive',
			'derived.open_space.derive',
			'derived.greenness.derive',
			'derived.urban_heat.derive',
			// a loader added after this table
			'derived.air_quality.derive'
		])
			expect([ref, loaderGroup(ref)]).toEqual([ref, 'build']);
	});
});

describe('a step that changed nothing', () => {
	it('is a download that fetched nothing', () => {
		expect(unchangedStep('OpenStreetMap.osm.download', {})).toBe(true);
		expect(unchangedStep('OpenStreetMap.osm.download', undefined)).toBe(true);
		expect(unchangedStep('derived.gtfs.download', { artifact_cache_hit: 1 })).toBe(true);
	});

	it('is a build step whose stored result was still right', () => {
		expect(unchangedStep('derived.ndvi_year.derive', { rehydrated_noop: 1 })).toBe(true);
	});

	it('is not a step that wrote, built or fetched anything', () => {
		// Its input came from the cache; its own table was written again.
		expect(unchangedStep('derived.ndvi_year.derive', { reused_ingestion: 1 })).toBe(false);
		expect(
			unchangedStep('derived.gtfs.derive', { artifact_cache_built: 1, artifact_cache_hit: 1 })
		).toBe(false);
		expect(unchangedStep('derived.ndvi_year.derive', { artifact_cache_forced: 1 })).toBe(false);
		expect(unchangedStep('derived.osm.download', { bytes_downloaded: 5 })).toBe(false);
		expect(unchangedStep('derived.network.derive', {})).toBe(false);
	});
});
