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

import RunFailureImplementation from './RunFailureImplementation.svelte';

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

function show(steps: FailedStep[], root: Incident | null = null, onCheckForUpdates = () => {}) {
	mocks.steps = steps;
	mocks.root = root;
	return render(RunFailureImplementation, {
		props: { projectId: 'p1', runId: 'r1', onRebuild: () => {}, onCheckForUpdates }
	});
}

// Each subtype with the code it arrives with: a loader's expectation failure, a
// plain error (refused inside a loader or the indicator planner), or a
// configuration the resolver refused.
test.each([
	['metric_crs_invalid', 'unknown_error', 'Edit map projection', 'region'],
	['no_schedulable_indicators', 'unknown_error', 'Edit indicators', 'indicators'],
	['directed_network_profile', 'unknown_error', 'Edit street network', 'network'],
	['osm_source_coverage_insufficient', 'expectation_failure', 'Edit OSM data', 'osm'],
	['osm_network_graph_empty', 'expectation_failure', 'Edit study area', 'region'],
	['region_source_invalid', 'unresolvable_config', 'Edit study area', 'region'],
	['population_source_invalid', 'unresolvable_config', 'Edit population', 'population'],
	['gtfs_service_day_invalid', 'unresolvable_config', 'Edit public transport', 'gtfs'],
	['indicator_settings_invalid', 'unresolvable_config', 'Edit indicators', 'indicators'],
	['project_identity_changed', 'unresolvable_config', 'Edit project name', 'general'],
	['custom_data_unsupported', 'unresolvable_config', 'Edit configuration', 'config']
])('%s (%s) sends the user to %s', async (subtype, code, label, section) => {
	await show([step(subtype, code)]);

	await expect
		.element(page.getByRole('link', { name: label }))
		.toHaveAttribute('href', `/projects/p1/settings/${section}`);
	// The same run fails the same way: running again would only repeat it.
	await expect.element(page.getByText(/Use Run again/)).not.toBeInTheDocument();
});

test('a source that is gone offers the run menu’s source update check', async () => {
	const check = vi.fn();
	await show(
		[
			{
				...step('source_pin_unavailable', 'unknown_error'),
				node_ref: 'derived.gtfs.download',
				technical_summary: 'SourcePinUnavailable: Transit timetable f-1: the pinned copy is gone'
			}
		],
		null,
		check
	);

	await expect
		.element(page.getByText('A source this project was prepared from is gone'))
		.toBeVisible();
	await expect
		.element(page.getByText(/^The Transit timetable f-1 this project was prepared from/))
		.toBeVisible();
	await expect
		.element(page.getByRole('link', { name: 'Edit configuration' }))
		.not.toBeInTheDocument();
	await page.getByRole('button', { name: 'Check for source updates' }).click();
	expect(check).toHaveBeenCalledOnce();
});

test('a run refused before any step ran is explained by its run incident', async () => {
	// No step failed: the configuration was refused at launch.
	await show([], incident('metric_crs_invalid'));

	await expect
		.element(page.getByText('The map projection does not fit this study area'))
		.toBeVisible();
	await expect
		.element(page.getByRole('link', { name: 'Edit map projection' }))
		.toHaveAttribute('href', '/projects/p1/settings/region');
});

test('a failed step outranks the run incident', async () => {
	await show([step('osm_source_coverage_insufficient')], incident('metric_crs_invalid'));

	await expect.element(page.getByRole('link', { name: 'Edit OSM data' })).toBeVisible();
	await expect
		.element(page.getByRole('link', { name: 'Edit map projection' }))
		.not.toBeInTheDocument();
});

test('storage lost before any step ran offers a rebuild, not a retry', async () => {
	await show(
		[],
		incident(null, { error_code: 'db_invalidated', severity: 'fatal', database_invalidated: true })
	);

	await expect.element(page.getByRole('button', { name: 'Rebuild project data' })).toBeVisible();
	await expect.element(page.getByText(/Use Run again/)).not.toBeInTheDocument();
});

test('a subtype the screen does not know opens General', async () => {
	// Not an inherited property either: the table is looked up by own key.
	await show([step('toString', 'unresolvable_config')]);

	await expect.element(page.getByText('Configuration incomplete')).toBeVisible();
	await expect
		.element(page.getByRole('link', { name: 'Edit configuration' }))
		.toHaveAttribute('href', '/projects/p1/settings/general');
});

test('any other data check still opens General', async () => {
	await show([step('value_out_of_range')]);

	await expect
		.element(page.getByRole('link', { name: 'Edit configuration' }))
		.toHaveAttribute('href', '/projects/p1/settings/general');
});

test('a failure worth repeating points at the run control instead of adding one', async () => {
	await show([step(null, 'db_locked')]);

	await expect.element(page.getByText('Use Run again at the top to try again.')).toBeVisible();
	await expect.element(page.getByRole('button', { name: 'Run again' })).not.toBeInTheDocument();
});

test('the card names a step the way the workflow panel does', async () => {
	await show([
		{ ...step('osm_network_graph_empty'), task_id: 't1', node_ref: 'derived.network.derive' },
		{ ...step(null, 'unknown_error'), task_id: 't2', node_ref: 'OpenStreetMap.osm.download' }
	]);

	await expect.element(page.getByText('Street network', { exact: true })).toBeVisible();
	await expect.element(page.getByText('OpenStreetMap', { exact: true })).toBeVisible();
});
