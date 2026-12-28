import { describe, expect, it } from 'vitest';
import {
	FETCHED_ROLES,
	LOADER_ORDER,
	REASONS,
	reasonText,
	affectedLine,
	isDownloadStep,
	loaderStepName,
	freshnessLabel,
	phaseActivity,
	phaseName,
	runCommandLabel,
	runLabel,
	sentenceCase,
	statusCondition,
	projectStatus,
	type ReasonCode
} from './vocabulary';

// The enums this module has to cover, transcribed from their definitions so a
// backend change fails HERE rather than rendering a raw enum to a user.
//   run status  — ghsci/storage/interfaces/workflow.py (task/phase status)
//   freshness   — Freshness = Literal[...] in the same file
//   component   — AnalysisComponentState.status in schema.d.ts
const RUN_STATUSES = [
	'not_started',
	'pending',
	'blocked',
	'ready',
	'running',
	'cancelling',
	'succeeded',
	'failed',
	'cancelled',
	'skipped'
];
const FRESHNESS = ['unavailable', 'missing', 'current', 'stale', 'blocked'];
const COMPONENT_STATUSES = ['missing', 'current', 'stale', 'running', 'failed', 'incomplete'];

const ALL_REASONS: ReasonCode[] = [
	'missing_map_layers',
	'missing_indicator_results',
	'missing_report',
	'settings_changed',
	'region_changed',
	'population_source_changed',
	'indicator_settings_changed',
	'upstream_output_changed',
	'previous_run_failed',
	'code_changed'
];

describe('labels', () => {
	it('gives every run status a word that is not the raw enum', () => {
		for (const status of RUN_STATUSES) {
			expect(runLabel(status), status).not.toBe(status);
		}
	});

	it('gives every freshness and component status a word that is not the raw enum', () => {
		for (const status of [...FRESHNESS, ...COMPONENT_STATUSES]) {
			expect(freshnessLabel(status), status).not.toBe(status);
		}
	});

	it('says the same thing about every flavour of out-of-date', () => {
		expect(freshnessLabel('incomplete')).toBe(freshnessLabel('stale'));
	});

	// The axes are separate on purpose: a task that finished is an event, an
	// output that is current is a property. Collapsing them is what produced
	// "Ready" on one page and "Complete" on another for one enum member.
	it('keeps a finished run distinct from a usable output', () => {
		expect(runLabel('succeeded')).toBe('Completed');
		expect(freshnessLabel('current')).toBe('Up to date');
	});

	it('calls a failure stopped, matching the failure banner and toast', () => {
		expect(runLabel('failed')).toBe('Stopped');
		expect(freshnessLabel('failed')).toBe('Stopped');
	});

	it('returns empty for absent input rather than the string "undefined"', () => {
		expect(runLabel(undefined)).toBe('');
		expect(freshnessLabel(null)).toBe('');
	});
});

// The Overview and the Analysis run chip offer the SAME command, so they must
// name it with the same words. They did not: the Overview hardcoded "Run the
// analysis" / "Update the analysis" while the bar said "Run analysis" / "Update
// analysis", and `incomplete` diverged further still — the Overview called it an
// update, the bar called it a first run.
describe('runCommandLabel', () => {
	// `running` is excluded on purpose: no run is offered while one is in flight,
	// so the table has no entry and the fallback would be a command nobody sees.
	const OFFERABLE = COMPONENT_STATUSES.filter((status) => status !== 'running');

	it('gives every offerable status an imperative that is not the raw enum', () => {
		for (const status of OFFERABLE) {
			expect(runCommandLabel(status), status).not.toBe(status);
			expect(runCommandLabel(status), status).not.toBe('');
		}
	});

	// The same collapse `freshnessLabel` makes: both are out of date, and the user's
	// question — and the command that answers it — is the same one.
	it('asks for the same command for every flavour of out-of-date', () => {
		expect(runCommandLabel('incomplete')).toBe(runCommandLabel('stale'));
	});

	// `current` returning "Run analysis" would offer a plain run the reconciler
	// refuses to honour (_NO_LAUNCH_STATUS), i.e. a guaranteed no-op button.
	it('names the forced re-run when the configuration has not changed', () => {
		expect(runCommandLabel('current')).not.toBe('Run analysis');
	});

	it('falls back rather than throwing on a status it has never seen', () => {
		expect(runCommandLabel('a_status_from_the_future')).toBe('Run analysis');
		expect(runCommandLabel(undefined)).toBe('Run analysis');
	});
});

describe('statusCondition', () => {
	it('buckets every member of both axes', () => {
		const known = new Set(['none', 'ok', 'busy', 'attention', 'error']);
		for (const status of [...RUN_STATUSES, ...FRESHNESS, ...COMPONENT_STATUSES]) {
			expect(known.has(statusCondition(status)), status).toBe(true);
		}
	});

	it('agrees with the labels on the states a user acts on', () => {
		expect(statusCondition('current')).toBe('ok');
		expect(statusCondition('succeeded')).toBe('ok');
		expect(statusCondition('running')).toBe('busy');
		expect(statusCondition('stale')).toBe('attention');
		expect(statusCondition('failed')).toBe('error');
	});

	it('treats an unknown status as neutral instead of throwing', () => {
		expect(statusCondition('something_new')).toBe('none');
	});
});

describe('phases', () => {
	it('derives the noun and the gerund from one record', () => {
		for (const key of ['data_preparation', 'indicator_computation', 'report_generation']) {
			expect(phaseName(key), key).not.toBe('');
			expect(phaseActivity(key), key).not.toBe('');
			expect(phaseActivity(key), key).not.toBe(phaseName(key));
		}
	});

	// '' not undefined: callers fall back with `|| '…'`, and `??` let '' through.
	it('returns empty for an unknown phase key', () => {
		expect(phaseName('nope')).toBe('');
		expect(phaseActivity(null)).toBe('');
	});
});

describe('reasons', () => {
	it('has copy for every reason code the API can send', () => {
		for (const code of ALL_REASONS) {
			expect(reasonText(code), code).not.toBe('');
		}
		expect(Object.keys(REASONS).sort()).toEqual([...ALL_REASONS].sort());
	});
});

// The inspector printed the node_ref itself — `OpenStreetMap.osm.raw_fetch|
// standardize_to_geoparquet` with its underscores swapped for spaces, truncated
// at the panel edge. Provider and step chain are addressing; the role is the name.
describe('loaderStepName names a data-preparation step', () => {
	it('names the step a loader runs, dropping the provider and the step chain', () => {
		expect(loaderStepName('OpenStreetMap.osm.raw_fetch|standardize_to_geoparquet')).toBe(
			'OpenStreetMap features'
		);
		expect(loaderStepName('derived.sample_points.derive')).toBe('Sample points');
		expect(loaderStepName('derived.region.derive')).toBe('Boundary');
	});

	it('names a source download by the dataset it fetches', () => {
		expect(loaderStepName('OpenStreetMap.osm.download')).toBe('OpenStreetMap data');
		expect(loaderStepName('derived.raster_grid.download')).toBe('Population data');
		expect(isDownloadStep('derived.raster_grid.download')).toBe(true);
		expect(isDownloadStep('derived.raster_grid.derive')).toBe(false);
	});

	// A loader added after this table must still produce a readable row, and must
	// not fall back to printing the provider or the steps.
	it('falls back to the role in sentence case, never the whole ref', () => {
		expect(loaderStepName('derived.air_quality.derive')).toBe('Air quality');
		expect(loaderStepName('malformed')).toBe('Malformed');
	});

	// The report phase plans one task per language, all on one template: named
	// by the template, three languages printed "Spatial" three times.
	it('names a report task by its language, so each language is its own row', () => {
		expect(loaderStepName('report.spatial.en')).toBe('English');
		expect(loaderStepName('report.spatial.es')).toBe('Spanish');
		expect(loaderStepName('report.spatial.zh-Hant')).toBe('Traditional Chinese');
	});
});

describe('sentenceCase', () => {
	it('capitalises once and unpicks separators', () => {
		expect(sentenceCase('raster_grid')).toBe('Raster grid');
		expect(sentenceCase('open-space')).toBe('Open space');
		expect(sentenceCase('')).toBe('');
	});
});

describe('projectStatus', () => {
	it('a draft that is not yet a project is not set up, never out of date', () => {
		expect(projectStatus('incomplete')).toEqual({ condition: 'none', label: 'Not set up' });
	});

	it('up to date with something missing is incomplete; any other state speaks first', () => {
		expect(projectStatus('current', true)).toEqual({
			condition: 'attention',
			label: 'Results incomplete'
		});
		for (const status of ['running', 'stale', 'failed'])
			expect(projectStatus(status, true)).toEqual(projectStatus(status));
	});

	it('every other status keeps its label and condition', () => {
		expect(projectStatus('current')).toEqual({ condition: 'ok', label: 'Up to date' });
		expect(projectStatus('running')).toEqual({ condition: 'busy', label: 'Running' });
		expect(projectStatus('stale')).toEqual({ condition: 'attention', label: 'Out of date' });
		expect(projectStatus('failed')).toEqual({ condition: 'error', label: 'Stopped' });
		expect(projectStatus('missing')).toEqual({ condition: 'none', label: 'Not run' });
		expect(projectStatus(null)).toEqual({ condition: 'none', label: 'Not run' });
	});
});

describe('affectedLine', () => {
	const node = (name: string, status: 'will_update' | 'will_check') => ({
		node: name,
		kind: name.split(':')[0] as 'loader' | 'indicator',
		status,
		reason_codes: []
	});

	// Removing a city's timetables: the stops are rebuilt and the report redrawn;
	// the transit indicators only check, and are counted, not named.
	it('says what a run updates, then what it checks', () => {
		const transit = Array.from({ length: 26 }, (_, i) => node(`indicator:pt_${i}`, 'will_check'));
		expect(
			affectedLine([
				node('loader:gtfs', 'will_update'),
				...transit,
				{ node: 'report', kind: 'report', status: 'will_update', reason_codes: [] }
			])
		).toBe('Updates: Transit stops, Report · Checks: 26 indicators');
	});

	it('names a step by the layer it makes, and one with no layer by its source', () => {
		expect(
			affectedLine([
				node('loader:region', 'will_update'),
				node('loader:osm', 'will_update'),
				node('loader:raster_grid', 'will_check'),
				node('indicator:walkability', 'will_check')
			])
		).toBe('Updates: Region, OpenStreetMap data · Checks: Population, 1 indicator');
		expect(affectedLine([node('loader:air_quality', 'will_check')])).toBe('Checks: Air quality');
	});

	it('is empty when nothing is named', () => {
		expect(affectedLine([])).toBe('');
	});
});

describe('raster layers', () => {
	it('names each step by the thing it gets or makes', () => {
		expect(loaderStepName('derived.ndvi_year.derive')).toBe('Sentinel-2 images, year');
		expect(loaderStepName('derived.landsat_hot_season.derive')).toBe('Landsat images, hot season');
		expect(loaderStepName('derived.s2_hot_season.derive')).toBe('Sentinel-2 images, hot season');
		expect(loaderStepName('derived.greenness.derive')).toBe('Greenness per grid cell');
		expect(loaderStepName('derived.urban_heat.derive')).toBe('Heat data per grid cell');
		expect(loaderStepName('derived.heat_season.derive')).toBe('MODIS temperature, hot season');
		// a download and the step that reads it are told apart by their names
		expect(loaderStepName('external_fetch.gtfs.download')).toBe('Transit timetable');
		expect(loaderStepName('derived.gtfs.derive')).toBe('Transit stops');
	});

	it('fetches the boundary, the custom areas and the satellite images; builds the rest', () => {
		expect([...FETCHED_ROLES].sort()).toEqual(
			[
				'custom_areas',
				'heat_season',
				'landsat_hot_season',
				'ndvi_year',
				'region',
				's2_hot_season'
			].sort()
		);
		for (const role of FETCHED_ROLES) expect(LOADER_ORDER).toContain(role);
	});

	it('lists the satellite images before what is made from them', () => {
		expect(LOADER_ORDER.indexOf('ndvi_year')).toBeLessThan(LOADER_ORDER.indexOf('greenness'));
		for (const role of ['s2_hot_season', 'landsat_hot_season']) {
			expect(LOADER_ORDER.indexOf(role)).toBeLessThan(LOADER_ORDER.indexOf('urban_heat'));
			// the season decides the composites' window
			expect(LOADER_ORDER.indexOf('heat_season')).toBeLessThan(LOADER_ORDER.indexOf(role));
		}
		expect(
			affectedLine([
				{ node: 'loader:heat_season', kind: 'loader', status: 'will_update', reason_codes: [] }
			])
		).toContain('Hot season');
		const line = affectedLine([
			{ node: 'loader:s2_hot_season', kind: 'loader', status: 'will_update', reason_codes: [] },
			{ node: 'loader:landsat_hot_season', kind: 'loader', status: 'will_update', reason_codes: [] }
		]);
		expect(line).toContain('Vegetation and built-up, hot season');
		expect(line).toContain('Surface temperature, hot season');
	});

	it('names the layer in what a run would update', () => {
		const line = affectedLine([
			{ node: 'loader:ndvi_year', kind: 'loader', status: 'will_update', reason_codes: [] }
		]);
		expect(line).toContain('NDVI, year');
	});
});
