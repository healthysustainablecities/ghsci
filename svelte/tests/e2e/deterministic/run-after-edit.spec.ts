// A settings edit and the Run command: the run is planned from the edit, and the
// command comes back once the edit has made the results out of date.
import { expect, test, type Page } from '@playwright/test';
import {
	ARTIFACT_SCENARIOS,
	FIXTURE_PROJECT_ID,
	installArtifactFixture
} from './artifact-fixtures';

type Sent = { method: string; path: string; body: Record<string, unknown> | null };

function record(page: Page): Sent[] {
	const sent: Sent[] = [];
	page.on('request', (request) => {
		const method = request.method();
		if (method === 'GET') return;
		sent.push({ method, path: new URL(request.url()).pathname, body: request.postDataJSON() });
	});
	return sent;
}

const runButton = (page: Page) =>
	page.getByRole('button', { name: /^(Run analysis|Update analysis|Re-run workflow|Run again)$/ });

test('Run pressed right after an edit is planned from the saved edit', async ({ page }) => {
	const sent = record(page);
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.settings_stale);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/settings/general`);
	await expect(runButton(page).first()).toBeVisible();
	await page.locator('#project-description').fill('edited just before Run');
	await runButton(page).first().click();
	await expect
		.poll(() => sent.some((s) => s.method === 'POST' && s.path.endsWith('/workflow-runs')))
		.toBe(true);
	const run = sent.findIndex((s) => s.method === 'POST' && s.path.endsWith('/workflow-runs'));
	const saved = sent.findIndex(
		(s) => s.method === 'PUT' && s.body?.description === 'edited just before Run'
	);
	expect(saved, 'the edit was sent before the run was started').toBeGreaterThanOrEqual(0);
	expect(saved).toBeLessThan(run);
});

test('the top bar offers a run after a saved edit made the results stale', async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
	let stale = false;
	const phase = (key: string, position: number) => ({
		id: `phase-${key}`,
		phase_key: key,
		position,
		status: 'succeeded',
		steps_total: 10,
		steps_done: 10,
		warning_count: 0,
		error: null,
		started_at: '2026-01-01T11:00:00Z',
		completed_at: '2026-01-01T12:00:00Z',
		in_run: true,
		freshness: stale ? 'stale' : 'current',
		tasks: []
	});
	await page.route('**/api/v1/projects/*/workflow-state', (route) =>
		route.fulfill({
			json: {
				workflow_run_id: 'run-1',
				status: 'succeeded',
				scope: 'through_descendants',
				target_phase: 'report_generation',
				error: null,
				waiting_reason: null,
				phases: [
					phase('data_preparation', 100),
					phase('indicator_computation', 200),
					phase('report_generation', 300)
				]
			}
		})
	);
	const part = (status: string) => ({
		status,
		run_id: null,
		completed_at: '2026-01-01T12:00:00Z',
		reason_codes: stale ? ['settings_changed'] : []
	});
	await page.route('**/api/v1/projects/*/analysis/state', (route) => {
		const status = stale ? 'stale' : 'current';
		return route.fulfill({
			json: {
				project_id: FIXTURE_PROJECT_ID,
				has_data: true,
				map_layers: part(status),
				indicators: part(status),
				results: part(status),
				overall_status: status,
				reasons: stale ? ['settings_changed'] : [],
				active_run_id: null,
				last_failed_phase_run_id: null
			}
		});
	});
	page.on('request', (request) => {
		if (request.method() === 'PUT' && request.url().endsWith('/draft')) stale = true;
	});
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/settings/general`);
	await expect(page.getByText('Up to date').first()).toBeVisible();
	await expect(runButton(page)).toHaveCount(0);
	await page.locator('#project-description').fill('an edit that makes the results stale');
	await expect.poll(() => stale, { timeout: 5000 }).toBe(true);
	await expect(runButton(page).first()).toBeVisible({ timeout: 10_000 });
});
