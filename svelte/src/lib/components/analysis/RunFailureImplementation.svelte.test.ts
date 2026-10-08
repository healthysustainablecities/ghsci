// Which setting a failed run sends the user to. The backend names a loader's own
// failure in `error_subtype` (the code is `expectation_failure` for all of them),
// and the screen routes on that, never on the message text.
import { page } from 'vitest/browser';
import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';
import type { FailedStep } from '#lib/api/diagnostics.js';

const mocks = vi.hoisted(() => ({ steps: [] as FailedStep[] }));

vi.mock('#lib/api/diagnostics.js', async (importOriginal) => ({
	...(await importOriginal<typeof import('#lib/api/diagnostics.js')>()),
	runDiagnosticsQuery: () => ({ data: { failed_steps: mocks.steps, root_incident: null } })
}));

import RunFailureImplementation from './RunFailureImplementation.svelte';

function step(error_subtype: string | null): FailedStep {
	return {
		task_id: 't1',
		node_ref: 'loader.network.execute',
		incident_id: 'i1',
		error_code: 'expectation_failure',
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

function show(error_subtype: string | null) {
	mocks.steps = [step(error_subtype)];
	return render(RunFailureImplementation, {
		props: { projectId: 'p1', runId: 'r1', onRetry: () => {}, onRebuild: () => {} }
	});
}

test('a region too large for the legacy build sends the user to Aggregation', async () => {
	await show('legacy_fold_too_large');

	await expect
		.element(page.getByRole('link', { name: 'Choose another grid' }))
		.toHaveAttribute('href', '/projects/p1/settings/aggregation');
	await expect.element(page.getByText(/choose a grid other than legacy GHSCI's/)).toBeVisible();
	// The same run fails the same way: Retry would only repeat it.
	await expect.element(page.getByRole('button', { name: 'Run again' })).not.toBeInTheDocument();
});

test('any other data check still opens General', async () => {
	await show('value_out_of_range');

	await expect
		.element(page.getByRole('link', { name: 'Edit configuration' }))
		.toHaveAttribute('href', '/projects/p1/settings/general');
});
