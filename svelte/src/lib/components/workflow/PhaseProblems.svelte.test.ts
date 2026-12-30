// Which setting a failed run sends the user to. The backend names the cause in
// `error_subtype` (a loader's own code, a configuration the resolver refused, a map
// projection that does not fit), and the screen routes on that, never on the
// message text.
import { page } from 'vitest/browser';
import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';
import type { FailedStep, Incident } from '#lib/api/diagnostics.js';

const mocks = vi.hoisted(() => ({
	steps: [] as FailedStep[],
	root: null as Incident | null
}));

vi.mock('#lib/api/diagnostics.js', async (importOriginal) => ({
	...(await importOriginal<typeof import('#lib/api/diagnostics.js')>()),
	runDiagnosticsQuery: () => ({
		data: { failed_steps: mocks.steps, root_incident: mocks.root }
	})
}));

import type { ProjectRun } from '#lib/workflow/projectRun.svelte.js';
import PhaseProblems from './PhaseProblems.svelte';
import type { WorkflowPhaseView } from './model';

const rebuild = vi.fn();
const getNewerData = vi.fn();
const phase = (over: Partial<WorkflowPhaseView> = {}): WorkflowPhaseView => ({
	key: 'data_preparation',
	label: 'Prepare data',
	status: 'failed',
	runId: 'r1',
	...over
});

function step(error_subtype: string | null, error_code = 'expectation_failure'): FailedStep {
	return {
		task_id: 't1',
		node_ref: 'loader.network.execute',
		incident_id: 'i1',
		error_code,
		error_subtype,
		severity: 'error',
		retryable: false,
		database_invalidated: false,
		user_message:
			'A data check did not pass: a step produced fewer records than this project requires.',
		technical_summary: 'ExpectationSuiteFailed: NetworkLoader: The legacy network build would hold',
		from_run_root: false
	};
}

function incident(error_subtype: string | null, overrides: Partial<Incident> = {}): Incident {
	return {
		id: 'i2',
		project_id: 'p1',
		run_id: 'r1',
		task_id: null,
		occurred_at: '2026-10-08T12:00:00Z',
		severity: 'error',
		error_code: 'unresolvable_config',
		error_subtype,
		component: 'worker',
		operation: 'prepare',
		user_message:
			'The build configuration is incomplete or inconsistent. Edit the project settings and try again.',
		technical_summary: 'UnresolvableConfigError: metric_crs must be a projected (metric) CRS',
		retryable: false,
		database_invalidated: false,
		code_version: 'test',
		runtime_versions: {},
		diagnostic_context: {},
		log_artifact_uri: null,
		created_at: '2026-10-08T12:00:00Z',
		...overrides
	};
}

function show(steps: FailedStep[], root: Incident | null = null, over = {}, act = true) {
	mocks.steps = steps;
	mocks.root = root;
	const run = { projectId: 'p1', running: false, rebuilding: false, rebuild, getNewerData };
	return render(PhaseProblems, {
		phase: phase(over),
		run: act ? (run as unknown as ProjectRun) : null
	});
}

// Each subtype with the code it arrives with: a loader's expectation failure, a
// plain error (refused inside a loader or the indicator planner), or a
// configuration the resolver refused.
test.each([
	['metric_crs_invalid', 'unknown_error', 'Edit map projection', 'study-area#projection'],
	['no_schedulable_indicators', 'unknown_error', 'Edit data sources', 'data-sources#population'],
	['directed_network_profile', 'unknown_error', 'Edit street network', 'pipeline#travel-mode'],
	[
		'osm_source_coverage_insufficient',
		'expectation_failure',
		'Edit OSM data',
		'data-sources#streets'
	],
	['osm_network_graph_empty', 'expectation_failure', 'Edit study area', 'study-area#boundary'],
	['region_source_invalid', 'unresolvable_config', 'Edit study area', 'study-area#boundary'],
	[
		'population_source_invalid',
		'unresolvable_config',
		'Edit population',
		'data-sources#population'
	],
	[
		'gtfs_service_day_invalid',
		'unresolvable_config',
		'Edit public transport',
		'data-sources#timetable-days'
	],
	[
		'indicator_settings_invalid',
		'unresolvable_config',
		'Edit indicators',
		'pipeline#indicator-parameters'
	],
	['project_identity_changed', 'unresolvable_config', 'Edit project name', 'project#name']
])('%s (%s) sends the user to %s', async (subtype, code, label, section) => {
	await show([step(subtype, code)]);

	await expect
		.element(page.getByRole('link', { name: label }))
		.toHaveAttribute('href', `/projects/p1/settings/${section}`);
});

test('a source that is gone offers to look for newer data', async () => {
	await show([
		{
			...step('source_pin_unavailable', 'unknown_error'),
			node_ref: 'derived.gtfs.download',
			dataset: 'Transit timetable f-1'
		}
	]);

	await expect
		.element(page.getByText('A source this project was prepared from is gone'))
		.toBeVisible();
	await expect
		.element(page.getByText(/^The Transit timetable f-1 this project was prepared from/))
		.toBeVisible();
	await expect
		.element(page.getByRole('link', { name: 'Edit configuration' }))
		.not.toBeInTheDocument();
	await page.getByRole('button', { name: 'Get newer data and update' }).click();
	expect(getNewerData).toHaveBeenCalledOnce();
});

test('a run refused before any step ran is explained by its run incident', async () => {
	// No step failed: the configuration was refused at launch.
	await show([], incident('metric_crs_invalid'));

	await expect
		.element(page.getByText('The map projection does not fit this study area'))
		.toBeVisible();
	await expect
		.element(page.getByRole('link', { name: 'Edit map projection' }))
		.toHaveAttribute('href', '/projects/p1/settings/study-area#projection');
});

test('a failed step outranks the run incident', async () => {
	await show([step('osm_source_coverage_insufficient')], incident('metric_crs_invalid'));

	await expect.element(page.getByRole('link', { name: 'Edit OSM data' })).toBeVisible();
	await expect
		.element(page.getByRole('link', { name: 'Edit map projection' }))
		.not.toBeInTheDocument();
});

test('storage lost before any step ran offers a rebuild, once confirmed', async () => {
	await show(
		[],
		incident(null, { error_code: 'db_invalidated', severity: 'fatal', database_invalidated: true })
	);

	await expect.element(page.getByRole('button', { name: 'Rebuild project data' })).toBeVisible();
	await page.getByRole('button', { name: 'Rebuild project data' }).click();
	expect(rebuild).not.toHaveBeenCalled();
	await page.getByRole('button', { name: 'Rebuild', exact: true }).click();
	expect(rebuild).toHaveBeenCalledOnce();
});

test('a subtype the screen does not know opens the Project page', async () => {
	// Not an inherited property either: the table is looked up by own key.
	await show([step('toString', 'unresolvable_config')]);

	await expect.element(page.getByText('Configuration incomplete')).toBeVisible();
	await expect
		.element(page.getByRole('link', { name: 'Edit configuration' }))
		.toHaveAttribute('href', '/projects/p1/settings/project#name');
});

test('any other data check still opens the Project page', async () => {
	await show([step('value_out_of_range')]);

	await expect
		.element(page.getByRole('link', { name: 'Edit configuration' }))
		.toHaveAttribute('href', '/projects/p1/settings/project#name');
});

test('steps that failed for one reason are one block, named as the phase’s rows are', async () => {
	const cause = (task_id: string, node_ref: string): FailedStep => ({
		...step(null, 'unknown_error'),
		task_id,
		incident_id: task_id,
		node_ref,
		user_message: 'Something went wrong.'
	});
	const screen = await show([cause('t1', 'a'), cause('t2', 'b')], null, {
		key: 'indicator_computation',
		tasks: [
			{ key: 'a', label: 'Population density', status: 'failed' },
			{ key: 'b', label: 'Street density', status: 'failed' }
		]
	});
	expect(screen.container.querySelectorAll('[data-testid="run-problem"]')).toHaveLength(1);
	await expect.element(page.getByText('2 steps failed for the same reason')).toBeVisible();
	await expect.element(page.getByText('Steps: Population density, Street density')).toBeVisible();
});

const satellite = (task_id: string, node_ref: string): FailedStep => ({
	...step(null, 'earth_engine_unavailable'),
	task_id,
	incident_id: task_id,
	node_ref,
	user_message:
		'Satellite images could not be read from Google Earth Engine, so the green space or heat results that depend on it were not measured. Ask whoever runs the server to check the Earth Engine account and its quota, then run again.',
	technical_summary: `EarthEngineError: ${node_ref}`
});

test('steps stopped by Earth Engine are one block under its own title, each error kept', async () => {
	const screen = await show([satellite('t1', 'a'), satellite('t2', 'b')], null, {
		tasks: [
			{ key: 'a', label: 'Green space', status: 'failed' },
			{ key: 'b', label: 'Heat', status: 'failed' }
		]
	});
	expect(screen.container.querySelectorAll('[data-testid="run-problem"]')).toHaveLength(1);
	await expect
		.element(page.getByText('Satellite images could not be read', { exact: true }))
		.toBeVisible();
	await expect.element(page.getByText(/from Google Earth Engine/)).toBeVisible();
	await expect.element(page.getByText('Steps: Green space, Heat')).toBeVisible();
	await page.getByText('Technical details').click();
	await expect.element(page.getByText('Detail: EarthEngineError: a')).toBeVisible();
	await expect.element(page.getByText('Detail: EarthEngineError: b')).toBeVisible();
	await expect.element(page.getByText('Step: b', { exact: true })).toBeVisible();
	await expect.element(page.getByText('Incident: t1', { exact: true })).toBeVisible();
	await expect.element(page.getByText('Incident: t2', { exact: true })).toBeVisible();
});

test('one step stopped by Earth Engine has the same title and is still named', async () => {
	await show([satellite('t1', 'a')], null, {
		tasks: [{ key: 'a', label: 'Green space', status: 'failed' }]
	});
	await expect
		.element(page.getByText('Satellite images could not be read', { exact: true }))
		.toBeVisible();
	await expect.element(page.getByText('Steps: Green space')).toBeVisible();
});

test('the raw error is folded away, with a way to pass it on', async () => {
	await show([step(null, 'db_locked')]);
	const raw = page.getByText(/ExpectationSuiteFailed/);
	await expect.element(raw).not.toBeVisible();
	await page.getByText('Technical details').click();
	await expect.element(raw).toBeVisible();
	const write = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue();
	await page.getByRole('button', { name: 'Copy details' }).click();
	expect(write).toHaveBeenCalledWith(expect.stringContaining('ExpectationSuiteFailed'));
	await expect.element(page.getByText('Copied')).toBeVisible();
});

test('an earlier run is explained, with nothing to press about it', async () => {
	await show([step('metric_crs_invalid')], null, {}, false);
	await expect
		.element(page.getByText('The map projection does not fit this study area'))
		.toBeVisible();
	expect(page.getByRole('link').query()).toBeNull();
});
