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
