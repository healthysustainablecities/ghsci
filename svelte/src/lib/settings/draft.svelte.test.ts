import { expect, test } from 'vitest';
import baseline from '../../../../tests/fixtures/project_config_schema_baseline.json';
import { applyGrid, defaultProjectDraft } from '#lib/stores/project/defaults.js';
import { isChanged, resetValue, restoreDefaults, setValue, valueOf } from './draft.svelte.js';
import { settingIds, settingOf } from './registry.js';
import { numberRuleAt, ruleAt, unknownKeys, type JsonSchema } from './schema.js';

const schema = baseline as JsonSchema;
const draft = (grid: 'legacy_grid' | 'canonical' = 'legacy_grid') => {
	const config = defaultProjectDraft();
	applyGrid(config, grid);
	return config;
};
const changed = (config: ReturnType<typeof draft>) =>
	settingIds.filter((id) => isChanged(id, config, schema));

test('every number has its limits from the server', () => {
	expect(numberRuleAt(schema, 'green_space.ndvi_threshold')).toMatchObject({ min: -1, max: 1 });
	expect(numberRuleAt(schema, 'sample_points.interval_m')).toMatchObject({ above: 0 });
	expect(numberRuleAt(schema, 'green_space.year')).toMatchObject({
		min: 2017,
		integer: true,
		optional: true
	});
});

test('a choice offers what the server takes, and nothing else', () => {
	for (const id of settingIds) {
		const { control, path } = settingOf(id);
		if (control.kind !== 'choice') continue;
		expect(control.options.map(({ value }) => value).toSorted(), path).toEqual(
			(ruleAt(schema, path).enum as string[]).toSorted()
		);
	}
});

test('a new project has nothing changed, and a worldwide grid is one change', () => {
	expect(changed(draft())).toEqual([]);
	expect(changed(draft('canonical'))).toEqual(['grid']);
});

test('what the grid decides is changed only against that grid', () => {
	const config = draft('canonical');
	config.sample_points!.clip_to_grid_cells = true;
	expect(changed(config)).toEqual(['grid', 'points-outside-grid']);
	resetValue('points-outside-grid', config, schema);
	expect(config.sample_points!.clip_to_grid_cells).toBe(false);
});

test('a minimum of 0 is no minimum', () => {
	const config = draft();
	expect(valueOf('min-open-space', config, schema)).toBe(0);
	setValue('min-open-space', config, 2);
	expect(config.open_space?.threshold).toMatchObject({ enabled: true, value: 2 });
	expect(changed(config)).toEqual(['min-open-space']);
	setValue('min-open-space', config, 0);
	expect(config.open_space?.threshold).toMatchObject({ enabled: false, value: null });
	expect(changed(config)).toEqual([]);
});

test('a merge radius of 0 counts every intersection', () => {
	const config = draft();
	setValue('intersection-radius', config, 0);
	expect(config.street_network?.intersection_count_tolerance_m).toBeNull();
	resetValue('intersection-radius', config, schema);
	expect(config.street_network?.intersection_count_tolerance_m).toBe(12);
});

test('what a project file leaves out is what the server uses, not what a new project has', () => {
	const config = draft();
	delete config.aggregation;
	delete config.methodology;
	delete config.sample_points;
	expect(changed(config)).toEqual(['grid']);
	config.aggregation = { method: 'legacy_grid' };
	expect(changed(config)).toEqual([
		'methodology',
		'points-outside-grid',
		'points-in-parks',
		'points-few-people'
	]);
});

test('a name no setting has is found, wherever it is', () => {
	expect(unknownKeys(schema, draft())).toEqual([]);
	expect(unknownKeys(schema, draft('canonical'))).toEqual([]);
	expect(
		unknownKeys(schema, {
			...draft(),
			targetyear: 2020,
			access_scores: { search_limt_m: 3000 },
			region: { kind: 'bounds', bbox: [1, 2, 3, 4], bufer_m: 1 },
			sources: { ...draft().sources, gtfs: [{ loader: 'gtfs_loader', metdata: {} }] },
			reporting: { languages: { en: { nme: 'x' } } }
		})
	).toEqual([
		'region.bufer_m',
		'sources.gtfs.0.metdata',
		'targetyear',
		'access_scores.search_limt_m',
		'reporting.languages.en.nme'
	]);
});

test('restoring defaults withdraws the accepted error and keeps the projection', () => {
	const config = draft();
	setValue('projection', config, '5635');
	setValue('projection-error', config, true);
	restoreDefaults(config, schema);
	expect(config.metric_crs).toEqual({ id: 'EPSG:5635', accept_distortion: false });
});

test('restoring defaults writes no accepted error where there is no projection', () => {
	const config = draft('canonical');
	restoreDefaults(config, schema);
	expect(config.metric_crs).toBeNull();
});

test('a blank projection is no projection', () => {
	const config = draft();
	setValue('projection', config, '  ');
	expect(config.metric_crs).toBeNull();
});
