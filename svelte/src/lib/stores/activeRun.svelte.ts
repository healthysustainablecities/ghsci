// Global, route-independent tracker for the project's in-flight pipeline run
// (indicator compute OR apply). The computation itself runs in a detached
// backend worker and completes regardless of the UI — this store just lets the
// app *follow* it from any route: a top-bar badge while running, a toast on
// completion, and re-attachment after navigation/refresh.
//
// It consumes the existing SSE stream `GET /api/v1/runs/{id}/events` (snapshot
// of run + all tasks on subscribe, then live deltas), so there's no polling.
import { browser } from '$app/environment';
import { SvelteMap } from 'svelte/reactivity';
import { toast } from 'svelte-sonner';
import { api } from '$lib/api/client';
import type { components } from '$lib/api/schema';

type RunResponse = components['schemas']['RunResponse'];
type TaskCounts = components['schemas']['TaskCounts'];

const TERMINAL = new Set(['succeeded', 'partial_success', 'failed', 'cancelled']);

/** Injectable so tests can supply a fake EventSource. */
export type EventSourceFactory = (url: string) => EventSource;

const EMPTY_COUNTS: TaskCounts = {
	total: 0,
	pending: 0,
	ready: 0,
	running: 0,
	succeeded: 0,
	failed: 0,
	skipped: 0,
	cancelled: 0
};

export class ActiveRun {
	runId = $state<string | null>(null);
	kind = $state<string | null>(null);
	status = $state<string | null>(null);
	counts = $state<TaskCounts | null>(null);
	/** Raw `node_ref` of the currently-running task (consumers format it). */
	currentStep = $state<string | null>(null);
	error = $state<string | null>(null);
	/** Set once each time a tracked run reaches a terminal status — the app shell
	 *  watches this to invalidate data queries so any open route refreshes. Carries
	 *  ``kind`` so consumers (e.g. the Indicators page) attach only to runs of the
	 *  kind they render — an apply failure must not surface as an indicator failure. */
	lastFinished = $state<{
		runId: string;
		status: string;
		projectId: string;
		kind: string;
	} | null>(null);

	#es: EventSource | null = null;
	#tasks = new SvelteMap<string, { status: string; node_ref: string }>();
	#projectId: string | null = null;
	// True once a LIVE (SSE, not seed) running/pending transition is observed — so a
	// re-attach that races a just-finished run (snapshot is already terminal) doesn't
	// fire a spurious completion toast for a run this session never saw running.
	#sawRunning = false;
	#mkEventSource: EventSourceFactory;

	constructor(mkEventSource: EventSourceFactory = (url) => new EventSource(url)) {
		this.#mkEventSource = mkEventSource;
	}

	get running(): boolean {
		return this.status === 'pending' || this.status === 'running';
	}

	/** Human label by run kind (apply rebuilds the map; everything else computes). */
	get label(): string {
		return this.kind === 'apply' || this.kind === 'partial_apply'
			? 'Building map data'
			: 'Computing indicators';
	}

	get done(): number {
		const c = this.counts;
		return c ? c.succeeded + c.failed + c.skipped + c.cancelled : 0;
	}

	get total(): number {
		return this.counts?.total ?? 0;
	}

	/** Re-attach to whatever run is in flight for `projectId` (or clear when idle).
	 *  Called on app load + whenever the open project changes, so a fresh page /
	 *  hard refresh finds a job that's still running. */
	async attachForProject(projectId: string | null): Promise<void> {
		if (!browser) return;
		if (projectId !== this.#projectId) {
			this.clear();
			// A different project's terminal banner/toast must not resurface when the
			// user later returns to the original project.
			this.lastFinished = null;
		}
		this.#projectId = projectId;
		if (!projectId) return;
		const { data } = await api.GET('/api/v1/projects/{project_id}/runs/in-flight', {
			params: { path: { project_id: projectId } }
		});
		// A later attach (project switch) may have superseded this in-flight fetch.
		if (this.#projectId !== projectId) return;
		if (data) this.track(data.id, data.kind, projectId, data);
	}

	/** Optimistically enter the running state on click — before the run_id exists —
	 *  so the whole UI (top-bar badge + the owning page) reacts immediately instead
	 *  of waiting on the trigger POST, which is 3-4s on a cold worker spawn. The
	 *  caller follows with `track()` once the POST returns the real run (swapping in
	 *  the SSE stream), or `clear()` to revert if it fails. */
	begin(kind: string, projectId: string): void {
		if (!browser) return;
		this.clear();
		this.kind = kind;
		this.#projectId = projectId;
		this.status = 'pending';
		this.counts = { ...EMPTY_COUNTS };
	}

	/** Begin tracking `runId` via SSE. `seed` (the RunResponse that discovered it)
	 *  primes status/counts before the first SSE snapshot arrives. */
	track(runId: string, kind: string, projectId?: string | null, seed?: RunResponse): void {
		if (!browser) return;
		if (this.runId === runId && this.#es) return; // already tracking this run
		this.clear();
		this.runId = runId;
		this.kind = kind;
		if (projectId !== undefined) this.#projectId = projectId;
		this.status = seed?.status ?? 'pending';
		this.counts = seed?.task_counts ?? { ...EMPTY_COUNTS };
		this.#openStream(runId);
	}

	clear(): void {
		this.#closeStream();
		this.runId = null;
		this.kind = null;
		this.status = null;
		this.counts = null;
		this.currentStep = null;
		this.error = null;
		this.#sawRunning = false;
		this.#tasks.clear();
	}

	#openStream(runId: string): void {
		const es = this.#mkEventSource(`/api/v1/runs/${runId}/events`);
		this.#es = es;
		es.addEventListener('run_status', (e) => this.#onRunStatus((e as MessageEvent).data));
		es.addEventListener('task_status', (e) => this.#onTaskStatus((e as MessageEvent).data));
		// A transient connection drop fires `error`; EventSource auto-reconnects and
		// the fresh snapshot re-syncs us — so we deliberately do NOT act on `error`.
		// Only an explicit `.close()` (on terminal) stops reconnection.
	}

	#closeStream(): void {
		this.#es?.close();
		this.#es = null;
	}

	#onRunStatus(raw: string): void {
		const ev = JSON.parse(raw) as { run_id: string; status: string };
		if (ev.run_id !== this.runId) return;
		this.status = ev.status;
		if (ev.status === 'pending' || ev.status === 'running') this.#sawRunning = true;
		if (TERMINAL.has(ev.status)) this.#finish(ev.status);
	}

	#onTaskStatus(raw: string): void {
		const ev = JSON.parse(raw) as {
			run_id: string;
			task_id: string;
			status: string;
			node_ref: string;
		};
		if (ev.run_id !== this.runId) return;
		this.#tasks.set(ev.task_id, { status: ev.status, node_ref: ev.node_ref });
		this.#recompute();
	}

	#recompute(): void {
		const vals = [...this.#tasks.values()];
		const tally = (s: string) => vals.filter((t) => t.status === s).length;
		this.counts = {
			// The SSE snapshot replays tasks one-by-one; keep the seeded/known total so
			// the badge denominator doesn't regress (3 → 1 → 2 → 3) on (re)attach.
			total: Math.max(this.counts?.total ?? 0, vals.length),
			pending: tally('pending'),
			ready: tally('ready'),
			running: tally('running'),
			succeeded: tally('succeeded'),
			failed: tally('failed'),
			skipped: tally('skipped'),
			cancelled: tally('cancelled')
		};
		this.currentStep = vals.find((t) => t.status === 'running')?.node_ref ?? null;
	}

	#finish(status: string): void {
		const runId = this.runId;
		const projectId = this.#projectId;
		const kind = this.kind ?? 'indicator_only';
		const sawRunning = this.#sawRunning;
		this.#closeStream();
		const label = this.label;
		// Only toast for a run we actually saw running this session — a re-attach that
		// races a just-finished run replays a terminal snapshot and must stay silent.
		if (sawRunning) {
			if (status === 'succeeded') toast.success(`${label} complete`);
			else if (status === 'partial_success') toast.warning(`${label} finished with warnings`);
			else if (status === 'failed') toast.error(`${label} failed`);
			else toast(`${label} cancelled`);
		}
		// Signal the app shell to refresh data queries (results/map) for this project —
		// always (even on a silent terminal-snapshot replay), so the data stays current.
		if (runId && projectId) this.lastFinished = { runId, status, projectId, kind };
		// Drop live tracking (the badge hides; the toast is the completion cue).
		this.clear();
	}
}

/** Process-wide singleton — the app shell drives it; pages + the top bar read it. */
export const activeRun = new ActiveRun();
