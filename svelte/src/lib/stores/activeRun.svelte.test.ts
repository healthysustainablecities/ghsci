import { beforeEach, expect, test, vi } from 'vitest';

// Hoisted so the (hoisted) vi.mock factories can reference them.
const { toastFns, get } = vi.hoisted(() => ({
	toastFns: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
	get: vi.fn()
}));

// Toast is a global singleton called on terminal; capture the calls.
vi.mock('svelte-sonner', () => ({ toast: Object.assign(vi.fn(), toastFns) }));
// attachForProject discovers the in-flight run via the API client.
vi.mock('$lib/api/client', () => ({ api: { GET: get } }));

import { ActiveRun } from './activeRun.svelte';

// Minimal controllable EventSource: capture instances + drive named events.
class FakeEventSource {
	url: string;
	closed = false;
	#listeners: Record<string, ((e: MessageEvent) => void)[]> = {};
	constructor(url: string) {
		this.url = url;
	}
	addEventListener(type: string, fn: (e: MessageEvent) => void) {
		(this.#listeners[type] ??= []).push(fn);
	}
	close() {
		this.closed = true;
	}
	emit(type: string, data: unknown) {
		for (const fn of this.#listeners[type] ?? []) {
			fn({ data: JSON.stringify(data) } as MessageEvent);
		}
	}
}

let sources: FakeEventSource[] = [];
const factory = (url: string) => {
	const es = new FakeEventSource(url);
	sources.push(es);
	return es as unknown as EventSource;
};

beforeEach(() => {
	sources = [];
	get.mockReset();
	toastFns.success.mockReset();
	toastFns.error.mockReset();
	toastFns.warning.mockReset();
});

test('track opens an SSE stream and reports running', () => {
	const run = new ActiveRun(factory);
	run.track('r1', 'indicator_computation', 'p1');
	expect(run.running).toBe(true);
	// ONE label for the one command; the phase lives in `phaseLabel`.
	expect(run.label).toBe('Running analysis');
	expect(run.phaseLabel).toBe('Computing indicators');
	expect(sources).toHaveLength(1);
	expect(sources[0].url).toBe('/api/v1/runs/r1/events');
});

test('this store no longer exposes progress counts (read-model owns them)', () => {
	const run = new ActiveRun(factory) as unknown as Record<string, unknown>;
	// Counts/steps were a lossy SSE-delta tally; progress now comes from the
	// authoritative read-model (runProgressCount). Guard against reintroduction.
	expect(run.counts).toBeUndefined();
	expect(run.done).toBeUndefined();
	expect(run.total).toBeUndefined();
	expect(run.currentStep).toBeUndefined();
});

test('run_status for a different run id is ignored', () => {
	const run = new ActiveRun(factory);
	run.track('r1', 'indicator_computation', 'p1');
	sources[0].emit('run_status', { run_id: 'OTHER', status: 'succeeded' });
	expect(run.running).toBe(true); // unchanged — not our run
	expect(run.runId).toBe('r1');
});

test('terminal run_status fires a toast, sets lastFinished (with kind), closes + clears', () => {
	const run = new ActiveRun(factory);
	run.track('r1', 'indicator_computation', 'p1');
	const es = sources[0];
	es.emit('run_status', { run_id: 'r1', status: 'running' }); // seen running this session
	es.emit('run_status', { run_id: 'r1', status: 'succeeded' });
	expect(toastFns.success).toHaveBeenCalledTimes(1);
	expect(run.lastFinished).toEqual({
		runId: 'r1',
		status: 'succeeded',
		projectId: 'p1',
		kind: 'indicator_computation'
	});
	expect(run.running).toBe(false);
	expect(run.runId).toBeNull(); // cleared, ready for the next run
	expect(es.closed).toBe(true); // stream explicitly closed (no reconnect loop)
});

test('a failed run toasts an error', () => {
	const run = new ActiveRun(factory);
	run.track('r1', 'indicator_computation', 'p1');
	sources[0].emit('run_status', { run_id: 'r1', status: 'running' });
	sources[0].emit('run_status', { run_id: 'r1', status: 'failed' });
	expect(toastFns.error).toHaveBeenCalledTimes(1);
});

test('a re-attach replaying a terminal snapshot signals completion WITHOUT a toast', () => {
	// Race: the run finished between the in-flight GET and the SSE snapshot, so the
	// very first event is terminal (never running). No spurious toast, but the data
	// still gets refreshed (lastFinished is set for the app-shell bridge).
	const run = new ActiveRun(factory);
	run.track('r1', 'indicator_computation', 'p1');
	sources[0].emit('run_status', { run_id: 'r1', status: 'succeeded' });
	expect(toastFns.success).not.toHaveBeenCalled();
	expect(run.lastFinished).toEqual({
		runId: 'r1',
		status: 'succeeded',
		projectId: 'p1',
		kind: 'indicator_computation'
	});
});

test('attachForProject discovers + tracks an in-flight run', async () => {
	get.mockResolvedValue({
		data: { id: 'r9', kind: 'data_preparation', status: 'running' }
	});
	const run = new ActiveRun(factory);
	await run.attachForProject('p1');
	expect(run.runId).toBe('r9');
	expect(run.kind).toBe('data_preparation');
	expect(run.label).toBe('Running analysis');
	expect(run.phaseLabel).toBe('Building input layers');
	expect(run.running).toBe(true);
	expect(sources).toHaveLength(1);
});

test('attachForProject with no in-flight run leaves it idle', async () => {
	get.mockResolvedValue({ data: null });
	const run = new ActiveRun(factory);
	await run.attachForProject('p1');
	expect(run.runId).toBeNull();
	expect(run.running).toBe(false);
	expect(sources).toHaveLength(0);
});
