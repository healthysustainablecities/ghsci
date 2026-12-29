import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { page } from 'vitest/browser';
import { currentRun } from '#lib/workflow/currentRun.svelte.js';
import type { ProjectRun } from '#lib/workflow/projectRun.svelte.js';
import { runStatus, type RunStatusInput } from '#lib/workflow/runStatus.js';
import RunStatusControl from './RunStatusControl.svelte';

const act = vi.fn();
beforeEach(() => {
	act.mockReset();
	currentRun.panelOpen = false;
	return page.viewport(1280, 800);
});

const KEYS = ['data_preparation', 'indicator_computation', 'report_generation'];
const all = (over: object) =>
	KEYS.map((key) => ({ key, label: key, status: 'succeeded', freshness: 'current', ...over }));

function props(over: Partial<RunStatusInput> = {}) {
	const input: RunStatusInput = {
		phases: all({}),
		running: false,
		action: { label: 'Update analysis', kind: 'run' },
		setup: null,
		notice: null,
		lastStatus: 'succeeded',
		...over
	};
	const run = $state({ status: runStatus(input), running: input.running, act });
	return { run: run as unknown as ProjectRun };
}
/** The same run, further on: a project keeps its run object. */
const becomes = (shown: ReturnType<typeof props>, over: Partial<RunStatusInput> = {}) =>
	Object.assign(shown.run, { status: props(over).run.status, running: over.running ?? false });
const RUNNING: Partial<RunStatusInput> = {
	phases: all({}).map((phase, at) =>
		at === 1 ? { ...phase, status: 'running', stepsTotal: 49, stepsDone: 12 } : phase
	),
	running: true,
	action: { label: 'Cancel', kind: 'cancel' }
};
const details = () => page.getByRole('button', { name: /Details/ });

test('its button carries the state in words, and opens and closes the panel', async () => {
	await render(RunStatusControl, props());
	await expect.element(details()).toHaveAccessibleName(/Up to date.*Details/);
	await expect.element(details()).toHaveAttribute('aria-expanded', 'false');
	await details().click();
	expect(currentRun.panelOpen).toBe(true);
	await expect.element(details()).toHaveAttribute('aria-expanded', 'true');
	await details().click();
	expect(currentRun.panelOpen).toBe(false);
});

test('short of room the pill gives way: its words end in an ellipsis, kept whole in a title', async () => {
	const screen = await render(RunStatusControl, props(RUNNING));
	const headline = screen.getByText('Computing indicators', { exact: true }).last().element();
	expect(headline.classList).toContain('truncate');
	expect(headline.getAttribute('title')).toBe(headline.textContent);
	expect(details().element().parentElement!.classList).not.toContain('shrink-0');
});

test('on a phone a run with no count says its words; with a count, the count stands for them', async () => {
	await page.viewport(375, 800);
	const headline = () => details().element().querySelector('span[title]')!;
	const shown = props({ ...RUNNING, notice: { kind: 'capacity', text: 'No free slot' } });
	await render(RunStatusControl, shown);
	expect(headline().classList).not.toContain('max-sm:sr-only');
	becomes(shown, RUNNING);
	await expect.poll(() => headline().classList.contains('max-sm:sr-only')).toBe(true);
	becomes(shown);
	await expect.element(details()).toHaveAccessibleName(/Up to date/);
	expect(headline().classList).toContain('max-sm:sr-only');
});

test('Cancel is in the pill on wide screens only; the panel has it below that', async () => {
	await render(RunStatusControl, props(RUNNING));
	const cancel = page.getByRole('button', { name: 'Cancel', exact: true }).element();
	expect(cancel.classList).toContain('max-xl:hidden');
});

test('the state’s one action is beside it, and does what it says', async () => {
	await render(RunStatusControl, props({ phases: all({ freshness: 'stale' }) }));
	await page.getByRole('button', { name: 'Update analysis' }).click();
	expect(act).toHaveBeenCalledWith('run');
});

test('setup’s action is a link to the first missing setting', async () => {
	await render(RunStatusControl, props({ setup: { label: 'Region', href: '/settings#region' } }));
	await expect
		.element(page.getByRole('link', { name: 'Finish setup' }))
		.toHaveAttribute('href', '/settings#region');
});

test('nothing beside it when nothing is asked for', async () => {
	const screen = await render(RunStatusControl, props());
	await expect.element(details()).toBeVisible();
	expect(screen.container.querySelectorAll('button')).toHaveLength(1);
});

test('a run the server is stopping reads as cancelling and cannot be cancelled twice', async () => {
	await render(
		RunStatusControl,
		props({ ...RUNNING, action: { label: 'Cancelling…', kind: 'cancel', disabled: true } })
	);
	await expect.element(details()).toHaveAccessibleName(/Cancelling the run/);
	await expect.element(page.getByRole('button', { name: 'Cancelling…' })).toBeDisabled();
});

test('until the state is known it says it is loading, not that nothing was run', async () => {
	await render(
		RunStatusControl,
		props({
			phases: all({ status: 'not_started', freshness: 'missing' }),
			notice: { kind: 'loading', text: 'Loading' }
		})
	);
	await expect.element(details()).toHaveAccessibleName(/Loading/);
	expect(page.getByText('Not run yet').query()).toBeNull();
});

test('a run is announced as it goes, and when it succeeds', async () => {
	const shown = props(RUNNING);
	await render(RunStatusControl, shown);
	const live = page.getByRole('status');
	await expect.element(live).toHaveTextContent('Computing indicators');
	becomes(shown);
	await expect.element(live).toHaveTextContent('Analysis complete');
	becomes(shown);
	await expect.element(live).toHaveTextContent('Analysis complete');
});

test('neither a cancelled run nor one not watched here is announced as complete', async () => {
	const shown = props();
	await render(RunStatusControl, shown);
	const live = page.getByRole('status');
	expect(live.element().textContent).toBe('');
	becomes(shown, RUNNING);
	await expect.element(live).toHaveTextContent('Computing indicators');
	becomes(shown, { lastStatus: 'cancelled' });
	await expect.poll(() => live.element().textContent).toBe('');
});
