import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { page, userEvent } from 'vitest/browser';

import type { HistoryRun } from '#lib/api/runHistory.svelte.js';
import type { WorkflowPhaseView } from './model';
import RunLog from './RunLogImplementation.svelte';

beforeEach(() => page.viewport(1280, 800));

function phases(statuses: [string, string, string]): WorkflowPhaseView[] {
	const keys = ['data_preparation', 'indicator_computation', 'report_generation'];
	const labels = ['Prepare data', 'Compute indicators', 'Generate report'];
	return keys.map((key, i) => ({
		key,
		label: labels[i],
		status: statuses[i],
		tasks: [{ key: `${key}-t`, label: `${labels[i]} step`, status: statuses[i] }]
	}));
}
const run = (id: string, status: string, scope = 'required'): HistoryRun => ({
	workflow_run_id: id,
	status,
	scope,
	target_phase: 'report_generation',
	phases: [
		{
			phase_key: 'data_preparation',
			in_run: true,
			started_at: '2026-12-10T10:00:00Z',
			completed_at: '2026-12-10T10:12:00Z'
		}
	] as HistoryRun['phases']
});
const ALL_OK = phases(['succeeded', 'succeeded', 'succeeded']);
const base = { summary: 'Update', onClose: () => {}, currentRunId: 'now' };

test('opens on the failed phase', async () => {
	render(RunLog, { ...base, phases: phases(['succeeded', 'failed', 'cancelled']) });
	await expect.element(page.getByText('Compute indicators step')).toBeVisible();
	await expect.element(page.getByText('Prepare data step')).not.toBeInTheDocument();
});

test('else the running one', async () => {
	render(RunLog, { ...base, phases: phases(['succeeded', 'running', 'pending']) });
	await expect.element(page.getByText('Compute indicators step')).toBeVisible();
});

test('else the last', async () => {
	render(RunLog, { ...base, phases: ALL_OK });
	await expect.element(page.getByText('Generate report step')).toBeVisible();
});

test('picking a phase shows its steps', async () => {
	render(RunLog, { ...base, phases: ALL_OK });
	await page.getByRole('button', { name: /Prepare data/ }).click();
	await expect.element(page.getByText('Prepare data step')).toBeVisible();
});

test('earlier runs: excludes the current, shows result, kind, duration; picking selects', async () => {
	const onSelectRun = vi.fn();
	render(RunLog, {
		...base,
		phases: ALL_OK,
		history: [run('now', 'succeeded'), run('a', 'failed', 'phase_only'), run('b', 'cancelled')],
		onSelectRun
	});
	await expect.element(page.getByRole('button', { name: 'Earlier runs (2)' })).toBeVisible();
	await expect.element(page.getByText('Stopped · One phase · 12m')).toBeVisible();
	await expect.element(page.getByText('Cancelled · Update · 12m')).toBeVisible();
	await page.getByRole('button', { name: /Stopped · One phase/ }).click();
	expect(onSelectRun).toHaveBeenCalledWith('a');
});

test('a run still going shows no duration; one without times shows none and does not crash', async () => {
	const going = run('g', 'running');
	going.phases = [
		...(going.phases ?? []),
		{ phase_key: 'indicator_computation', in_run: true, started_at: '2026-12-10T10:13:00Z' }
	] as HistoryRun['phases'];
	const bare = { ...run('n', 'pending'), phases: [] };
	render(RunLog, { ...base, phases: ALL_OK, history: [going, bare] });
	await expect.element(page.getByText('Running · Update', { exact: true })).toBeInTheDocument();
	await expect.element(page.getByText('Queued · Update', { exact: true })).toBeInTheDocument();
	await expect.element(page.getByText('—')).toBeInTheDocument();
});

test('an earlier run reads only its own phases, not ones backfilled from another run', async () => {
	// A one-phase run: data preparation came from a run days before.
	const one: HistoryRun = {
		...run('p', 'succeeded', 'phase_only'),
		phases: [
			{
				phase_key: 'data_preparation',
				in_run: false,
				started_at: '2026-12-01T08:00:00Z',
				completed_at: '2026-12-01T08:30:00Z'
			},
			{
				phase_key: 'indicator_computation',
				in_run: true,
				started_at: '2026-12-10T10:00:00Z',
				completed_at: '2026-12-10T10:05:00Z'
			}
		] as HistoryRun['phases']
	};
	render(RunLog, { ...base, phases: ALL_OK, history: [one] });
	await expect.element(page.getByText('Completed · One phase · 5m')).toBeVisible();
	await expect.element(page.getByText(/1 Dec/)).not.toBeInTheDocument();
});

test('the header describes the earlier run being viewed', async () => {
	render(RunLog, {
		...base,
		summary: 'Last run succeeded',
		phases: ALL_OK,
		history: [run('a', 'failed', 'phase_only')],
		selectedRunId: 'a'
	});
	expect(document.querySelector('header')?.textContent).toMatch(/Stopped · One phase/);
	await expect.element(page.getByText('Last run succeeded')).not.toBeInTheDocument();
});

test('Back to latest clears the selection', async () => {
	const onSelectRun = vi.fn();
	render(RunLog, {
		...base,
		phases: ALL_OK,
		history: [run('a', 'failed')],
		selectedRunId: 'a',
		onSelectRun
	});
	await page.getByRole('button', { name: 'Back to latest' }).click();
	expect(onSelectRun).toHaveBeenCalledWith(null);
});

test('phone: earlier runs fold behind a toggle', async () => {
	await page.viewport(375, 800);
	render(RunLog, { ...base, phases: ALL_OK, history: [run('a', 'failed')] });
	const toggle = page.getByRole('button', { name: 'Earlier runs (1)' });
	// The test page loads no stylesheet, so the fold is asserted by its class.
	const fold = () => page.getByTestId('earlier-runs').element();
	await expect.element(toggle).toHaveAttribute('aria-expanded', 'false');
	expect(fold().className).toContain('max-sm:hidden');
	await toggle.click();
	await expect.element(toggle).toHaveAttribute('aria-expanded', 'true');
	expect(fold().className).not.toContain('max-sm:hidden');
});

test('Escape closes', async () => {
	const onClose = vi.fn();
	render(RunLog, { ...base, onClose, phases: ALL_OK });
	await userEvent.keyboard('{Escape}');
	expect(onClose).toHaveBeenCalled();
});

test('opening moves focus into the log; closing returns it to the opener', async () => {
	const opener = document.createElement('button');
	opener.textContent = 'See why in the log';
	document.body.append(opener);
	opener.focus();
	const screen = await render(RunLog, { ...base, phases: ALL_OK });
	await expect.poll(() => document.activeElement?.getAttribute('aria-label')).toBe('Run log');
	screen.unmount();
	expect(document.activeElement).toBe(opener);
	opener.remove();
});

test('an opener that left with its popover hands focus back to the run chip', async () => {
	const chip = document.createElement('button');
	chip.setAttribute('data-run-chip', '');
	document.body.append(chip);
	const opener = document.createElement('button');
	document.body.append(opener);
	opener.focus();
	const screen = await render(RunLog, { ...base, phases: ALL_OK });
	await expect.poll(() => document.activeElement?.getAttribute('aria-label')).toBe('Run log');
	// The summary's Log button goes with the popover that held it.
	opener.remove();
	screen.unmount();
	expect(document.activeElement).toBe(chip);
	chip.remove();
});

test('Escape inside an open popover does not close the log', async () => {
	const onClose = vi.fn();
	render(RunLog, { ...base, onClose, phases: ALL_OK });
	const section = page.getByRole('region', { name: 'Run log' }).element();
	// A popover's own Escape handler claims the key before it bubbles here.
	const escape = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true });
	escape.preventDefault();
	section.dispatchEvent(escape);
	expect(onClose).not.toHaveBeenCalled();
});

// The poll answers the same state for as long as one step runs (minutes for the
// routing steps), so the phase list cannot wait for new props to move its clock.
test('the running phase’s time in the phase list counts on between polls', async () => {
	const running: WorkflowPhaseView[] = [
		{
			key: 'indicator_computation',
			label: 'Compute indicators',
			status: 'running',
			stepsTotal: 58,
			stepsDone: 3,
			startedAt: new Date(Date.now() - 5_000).toISOString(),
			tasks: []
		}
	];
	render(RunLog, { ...base, phases: running });
	const row = page
		.getByRole('navigation', { name: 'Phases' })
		.getByRole('button', { name: /Compute indicators/ });
	const seconds = () => Number(/(\d+)s\s*$/.exec(row.element().textContent ?? '')?.[1]);
	await expect.poll(seconds).toBeGreaterThan(0);
	const first = seconds();
	await expect.poll(seconds, { timeout: 4_000 }).toBeGreaterThan(first);
});
