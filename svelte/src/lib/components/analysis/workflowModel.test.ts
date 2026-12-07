import { describe, expect, it } from 'vitest';
import { loaderGroup } from './workflowModel';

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
