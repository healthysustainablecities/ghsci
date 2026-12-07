import { expect, test } from 'vitest';
import { failurePresentation, type FailedStep } from './diagnostics.js';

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

test('custom areas that cannot be read send the user to the aggregation page', () => {
	expect(failurePresentation(step).settings?.section).toBe('aggregation');
});

test('a source the project was prepared from that is gone asks for a source update check', () => {
	const gone = failurePresentation({
		...step,
		node_ref: 'OpenStreetMap.osm.download',
		error_code: 'unknown_error',
		error_subtype: 'source_pin_unavailable',
		technical_summary:
			'SourcePinUnavailable: OpenStreetMap extract: the pinned extract is gone; Check for source updates'
	});
	expect(gone.title).toBe('A source this project was prepared from is gone');
	expect(gone.message).toBe(
		"The OpenStreetMap extract this project was prepared from is no longer available. Choose Check for source updates in the run button's menu to move to the current one; results will change."
	);
	expect(gone.action).toBe('update');
	expect(gone.showRetry).toBe(false);
	expect(gone.settings).toBeUndefined();
});

test('the codes it replaced are gone from the catalogue', () => {
	for (const subtype of ['osm_newer_extract_available', 'gtfs_feed_changed'])
		expect(failurePresentation({ ...step, error_subtype: subtype }).settings).toBeUndefined();
});
