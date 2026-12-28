import { expect, test } from 'vitest';
import { defaultProjectDraft } from '#lib/stores/project/defaults.js';
import type { GtfsSource, ProjectDraftConfig } from '#lib/stores/project/types.js';
import { needs } from './readiness';

/** A project that can run. */
function ready(): ProjectDraftConfig {
	return {
		...defaultProjectDraft(),
		country: { code: 'IT' },
		region: { kind: 'place', query: 'Turin, Italy', osm_type: 'relation', osm_id: 44880 }
	};
}

test('a project with a name, a country and a study area can run', () => {
	expect(needs(ready())).toEqual([]);
});

test.each<[string, ProjectDraftConfig['region'], boolean]>([
	['a place without its boundary', { kind: 'place', query: 'Turin' }, false],
	['no corners', { kind: 'bounds' }, false],
	['corners', { kind: 'bounds', bbox: [7.5, 45, 7.8, 45.2] }, true],
	['no file', { kind: 'file' }, false],
	['a file', { kind: 'file', path: '/uploads/region.gpkg' }, true],
	['no WKT', { kind: 'wkt' }, false],
	['WKT', { kind: 'wkt', wkt: 'POLYGON((0 0,1 0,1 1,0 1,0 0))' }, true],
	['no GeoJSON', { kind: 'geojson' }, false],
	['GeoJSON', { kind: 'geojson', geojson: { type: 'Polygon', coordinates: [] } }, true]
])('a study area of %s', (_name, region, enough) => {
	expect(needs({ ...ready(), region })).toEqual(enough ? [] : ['boundary']);
});

test('a chosen file that is not there yet is needed', () => {
	const config = ready();
	config.sources.population.params = {};
	config.sources.osm!.params = {};
	config.custom_areas = { report_by_areas: true };
	expect(needs(config)).toEqual(['own-areas', 'population', 'streets']);
	config.sources.population.params = { source_path: 'uploads/turin.tif' };
	config.sources.osm!.params = { source_path: 'uploads/turin.pbf' };
	config.custom_areas.path = 'uploads/areas.gpkg';
	expect(needs(config)).toEqual([]);
});

const timetable = (params: GtfsSource['params']): GtfsSource => ({
	loader: 'gtfs_loader',
	params,
	metadata: { title: 'T', attribution: 'T', license: 'custom', citations: ['T'] }
});

test('timetables are optional, but one that is listed names its file or feed', () => {
	const config = ready();
	config.sources.gtfs = [timetable({ representative_date: '20260618' })];
	expect(needs(config)).toEqual(['timetables']);
	config.sources.gtfs = [
		timetable({ source_path: '/a.zip', time_window: { start: '06:30:00', end: '20:00:00' } }),
		timetable({ fetch: { provider: 'mobilitydatabase', feed_id: 'mdb-2666' } })
	];
	expect(needs(config)).toEqual([]);
});

test('what is needed comes in the order of the pages: the first is what to do next', () => {
	const config = ready();
	config.country = null;
	config.region = { kind: 'place' };
	config.sources.population.params = {};
	expect(needs(config)).toEqual(['country', 'boundary', 'population']);
});
