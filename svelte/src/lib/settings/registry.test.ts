import { expect, test } from 'vitest';
import baseline from '../../../../tests/fixtures/project_config_schema_baseline.json';
import { settingForPath, settingIds, settingLink, settingOf } from './registry.js';
import { ruleAt, type JsonSchema } from './schema.js';

test.each([
	['/sources/osm/params', 'streets'],
	['/sources/gtfs/0/params', 'timetables'],
	['/region/bbox', 'boundary'],
	['/region/buffer_m', 'buffer'],
	['/metric_crs', 'projection'],
	['/methodology', 'methodology'],
	['/open_space/threshold/value', 'min-open-space'],
	['/urban_heat', 'hot-season'],
	['/custom_areas/path', 'own-areas'],
	['/documentation/authors/0', 'report-authors'],
	['/reporting/languages/en', 'report-languages'],
	['/codename', 'name'],
	['/poi/who_destinations_path', 'destination-files']
])('%s is %s', (path, id) => {
	expect(settingForPath(path)).toBe(id);
});

test('every part of the project file is some setting', () => {
	for (const key of Object.keys(baseline.properties))
		expect(settingForPath(`/${key}`), key).not.toBeNull();
});

test('every setting is a place the project file has', () => {
	// The schema leaves a source's own parameters open.
	for (const id of settingIds.filter((one) => !settingOf(one).path.includes('.params.')))
		expect(Object.keys(ruleAt(baseline as JsonSchema, settingOf(id).path)), id).not.toEqual([]);
});

test('a link leads to the row on its page', () => {
	expect(settingLink('p1', 'buffer')).toBe('/projects/p1/settings/study-area#buffer');
});
