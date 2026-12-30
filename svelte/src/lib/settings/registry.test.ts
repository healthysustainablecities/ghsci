import { expect, test } from 'vitest';
import baseline from '../../../../tests/fixtures/project_config_schema_baseline.json';
import { defaultProjectDraft } from '#lib/stores/project/defaults.js';
import { setValue, valueOf } from './draft.svelte.js';
import { settingForPath, settingIds, settingLink, settingOf } from './registry.js';
import { ruleAt, type JsonSchema } from './schema.js';

test.each([
	['/sources/osm/params', 'streets'],
	['/sources/gtfs/0/params', 'timetables'],
	['/region/bbox', 'boundary'],
	['/region/buffer_m', 'buffer'],
	['/metric_crs', 'projection'],
	['/metric_crs/accept_distortion', 'projection-error'],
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

test('a new projection drops the accepted error, and no projection is nothing', () => {
	const { write } = settingOf('projection').stored!;
	expect(write!('epsg:32630')).toEqual({ id: 'EPSG:32630' });
	expect(write!('')).toBeNull();
});

test('the accepted error is a yes or no on the projection', () => {
	const config = defaultProjectDraft();
	setValue('projection', config, '5635');
	expect(valueOf('projection-error', config, baseline as JsonSchema)).toBe(false);
	setValue('projection-error', config, true);
	expect(config.metric_crs).toEqual({ id: 'EPSG:5635', accept_distortion: true });
	setValue('projection', config, '32630');
	expect(config.metric_crs).toEqual({ id: 'EPSG:32630' });
});
