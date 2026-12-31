import { expect, test } from 'vitest';
import * as m from '#lib/paraglide/messages.js';
import {
	failurePresentation,
	runScopedStep,
	type FailedStep,
	type Incident
} from './diagnostics.js';

const step: FailedStep = {
	task_id: 't1',
	node_ref: 'loader.custom_areas.execute',
	incident_id: 'i1',
	error_code: 'unresolvable_config',
	error_subtype: 'custom_areas_source_invalid',
	severity: 'error',
	retryable: false,
	database_invalidated: false,
	user_message: 'The custom areas could not be read.',
	technical_summary: 'RegionResolutionError',
	from_run_root: false
};

test('custom areas that cannot be read send the user to their setting', () => {
	expect(failurePresentation(step).settings?.id).toBe('own-areas');
});

test('a source the project was prepared from that is gone asks for a source update check', () => {
	const gone = failurePresentation({
		...step,
		node_ref: 'OpenStreetMap.osm.download',
		error_code: 'unknown_error',
		error_subtype: 'source_pin_unavailable',
		technical_summary: 'Wrapped: something else',
		dataset: 'OpenStreetMap extract'
	});
	expect(gone.title).toBe('A source this project was prepared from is gone');
	expect(gone.message).toBe(
		'The OpenStreetMap extract this project was prepared from is no longer available. Choose Get newer data and update only if you want to use the current version. Results may change.'
	);
	expect(gone.action).toBe('update');
	expect(gone.showRetry).toBe(false);
	expect(gone.settings).toBeUndefined();
});

test('a gone source the failure does not name is called by its step', () => {
	const gone = failurePresentation({
		...step,
		node_ref: 'OpenStreetMap.osm.download',
		error_subtype: 'source_pin_unavailable',
		technical_summary: 'SourcePinUnavailable: OpenStreetMap extract: gone'
	});
	expect(gone.message).toMatch(/^The OpenStreetMap data this project was prepared from/);
});

test('a run-scoped failure keeps the source its incident names', () => {
	const incident = {
		id: 'i2',
		component: 'worker',
		error_code: 'unknown_error',
		error_subtype: 'source_pin_unavailable',
		severity: 'error',
		retryable: false,
		database_invalidated: false,
		user_message: 'm',
		technical_summary: 's',
		diagnostic_context: { dataset: 'Population' }
	} as unknown as Incident;
	expect(runScopedStep(incident).dataset).toBe('Population');
});

test('a refused timetable points to its settings, while an interruption keeps retry', () => {
	const source = {
		...step,
		node_ref: 'derived.gtfs.download',
		error_code: 'source_fetch_failed',
		error_subtype: 'source_access_denied'
	};
	const refused = failurePresentation(source);
	expect(refused.settings?.id).toBe('timetables');
	expect(refused.message).toContain('refused');
	const map = failurePresentation({ ...source, node_ref: 'OpenStreetMap.osm.download' });
	expect(map.settings).toBeUndefined();
	expect(map.action).toBe('retry');
	const interrupted = failurePresentation({ ...source, error_subtype: 'source_interrupted' });
	expect(interrupted.showRetry).toBe(true);
	expect(interrupted.message).toContain('Run again');
	expect(failurePresentation({ ...source, error_subtype: 'source_unavailable' }).message).toContain(
		'later'
	);
	expect(failurePresentation({ ...source, error_subtype: null }).message).toBe(source.user_message);
});

test('a run Earth Engine stopped has its own title and keeps retry', () => {
	const shown = failurePresentation({
		...step,
		node_ref: 'loader.urban_heat.execute',
		error_code: 'earth_engine_unavailable',
		error_subtype: null
	});
	expect(shown.title).toBe('Satellite images could not be read');
	expect(shown.action).toBe('retry');
	expect(shown.showRetry).toBe(true);
});

test.each(['en', 'es'] as const)(
	'a refused projection names the switch that keeps it, by its label (%s)',
	(locale) => {
		expect(m.run_failure_projection_message({}, { locale })).toContain(
			m.setting_projection_error({}, { locale })
		);
	}
);

test('a projection the project database misreads points to its setting, not to the switch', () => {
	const shown = failurePresentation({
		...step,
		node_ref: 'derived.sample_points',
		error_code: 'unresolvable_config',
		error_subtype: 'metric_crs_not_stored'
	});
	expect(shown.settings?.id).toBe('projection');
	expect(shown.message).toContain('UTM');
	expect(shown.message).not.toContain('4 %');
});
