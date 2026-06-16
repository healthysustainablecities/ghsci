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
	run.track('r1', 'indicator_only', 'p1');
	expect(run.running).toBe(true);
	expect(run.label).toBe('Computing indicators');
	expect(sources).toHaveLength(1);
	expect(sources[0].url).toBe('/api/v1/runs/r1/events');
});

test('task_status deltas drive counts + currentStep', () => {
	const run = new ActiveRun(factory);
	run.track('r1', 'indicator_only', 'p1');
	const es = sources[0];
	es.emit('run_status', { run_id: 'r1', status: 'running' });
	es.emit('task_status', { run_id: 'r1', task_id: 't1', status: 'succeeded', node_ref: 'a' });
	es.emit('task_status', { run_id: 'r1', task_id: 't2', status: 'running', node_ref: 'b' });
	expect(run.total).toBe(2);
	expect(run.done).toBe(1);
	expect(run.currentStep).toBe('b');
});

test('events for a different run id are ignored', () => {
	const run = new ActiveRun(factory);
	run.track('r1', 'indicator_only', 'p1');
	sources[0].emit('task_status', {
		run_id: 'OTHER',
		task_id: 'x',
		status: 'succeeded',
		node_ref: 'z'
	});
	expect(run.total).toBe(0);
});

test('terminal run_status fires a toast, sets lastFinished (with kind), closes + clears', () => {
	const run = new ActiveRun(factory);
	run.track('r1', 'indicator_only', 'p1');
	const es = sources[0];
	es.emit('run_status', { run_id: 'r1', status: 'running' }); // seen running this session
	es.emit('run_status', { run_id: 'r1', status: 'succeeded' });
	expect(toastFns.success).toHaveBeenCalledTimes(1);
	expect(run.lastFinished).toEqual({
		runId: 'r1',
		status: 'succeeded',
		projectId: 'p1',
		kind: 'indicator_only'
	});
	expect(run.running).toBe(false);
	expect(run.runId).toBeNull(); // cleared, ready for the next run
	expect(es.closed).toBe(true); // stream explicitly closed (no reconnect loop)
});

test('a failed run toasts an error', () => {
	const run = new ActiveRun(factory);
	run.track('r1', 'indicator_only', 'p1');
	sources[0].emit('run_status', { run_id: 'r1', status: 'running' });
	sources[0].emit('run_status', { run_id: 'r1', status: 'failed' });
	expect(toastFns.error).toHaveBeenCalledTimes(1);
});

test('a re-attach replaying a terminal snapshot signals completion WITHOUT a toast', () => {
	// Race: the run finished between the in-flight GET and the SSE snapshot, so the
	// very first event is terminal (never running). No spurious toast, but the data
	// still gets refreshed (lastFinished is set for the app-shell bridge).
	const run = new ActiveRun(factory);
	run.track('r1', 'indicator_only', 'p1');
	sources[0].emit('run_status', { run_id: 'r1', status: 'succeeded' });
	expect(toastFns.success).not.toHaveBeenCalled();
	expect(run.lastFinished).toEqual({
		runId: 'r1',
		status: 'succeeded',
		projectId: 'p1',
		kind: 'indicator_only'
	});
});

test('the seeded total is not regressed by the snapshot task replay', async () => {
	get.mockResolvedValue({
		data: {
			id: 'r9',
			kind: 'indicator_only',
			status: 'running',
			task_counts: {
				total: 3,
				pending: 2,
				ready: 0,
				running: 0,
				succeeded: 1,
				failed: 0,
				skipped: 0,
				cancelled: 0
			}
		}
	});
	const run = new ActiveRun(factory);
	await run.attachForProject('p1');
	expect(run.total).toBe(3);
	// The SSE snapshot replays tasks one-by-one — the denominator must hold at 3.
	sources[0].emit('task_status', {
		run_id: 'r9',
		task_id: 't1',
		status: 'succeeded',
		node_ref: 'a'
	});
	expect(run.total).toBe(3);
	sources[0].emit('task_status', { run_id: 'r9', task_id: 't2', status: 'running', node_ref: 'b' });
	expect(run.total).toBe(3);
});

test('attachForProject discovers + tracks an in-flight run', async () => {
	get.mockResolvedValue({
		data: {
			id: 'r9',
			kind: 'apply',
			status: 'running',
			task_counts: {
				total: 3,
				pending: 2,
				ready: 0,
				running: 0,
				succeeded: 1,
				failed: 0,
				skipped: 0,
				cancelled: 0
			}
		}
	});
	const run = new ActiveRun(factory);
	await run.attachForProject('p1');
	expect(run.runId).toBe('r9');
	expect(run.kind).toBe('apply');
	expect(run.label).toBe('Building map data');
	expect(run.running).toBe(true);
	expect(run.done).toBe(1);
	expect(run.total).toBe(3);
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
