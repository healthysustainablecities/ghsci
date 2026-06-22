<script lang="ts">
	// Indicators: the project's indicator catalog with computed status, and the
	// explicit "Compute indicators" action. The backend decides whether map layers
	// must be rebuilt before indicators.
	//
	// Presentation: indicators are grouped into family cards (expanded by default),
	// one row per catalog indicator (see $lib/components/indicators/logical.ts).
	// The catalog is a single unified set — one slug per metric.
	import { goto } from '$app/navigation';
	import { toast } from 'svelte-sonner';
	import { analysisStateQuery, analysisNeedsUpdate, reconcileAnalysis } from '$lib/api/analysis';
	import { projectIndicatorsQuery } from '$lib/api/indicators';
	import { RUN_TERMINAL, runFailuresQuery, runProgressQuery } from '$lib/api/layers';
	import { liveFromSteps, runProgressCount } from '$lib/api/runProgress';
	import { problemMessage } from '$lib/api/submit';
	import IndicatorFamilySection from '$lib/components/indicators/IndicatorFamilySection.svelte';
	import { groupByFamily } from '$lib/components/indicators/logical';
	import RunIndicator from '$lib/components/nav/RunIndicator.svelte';
	import { Button } from '$lib/components/ui/button';
	import { LoadingState } from '$lib/components/ui/loading-state';
	import { Progress } from '$lib/components/ui/progress';
	import { Spinner } from '$lib/components/ui/spinner';
	import { activeRun } from '$lib/stores/activeRun.svelte';
	import { projectStore } from '$lib/stores/project.svelte';
	import { topbar } from '$lib/stores/topbar.svelte';
	import { Calculator } from '@lucide/svelte';
	import { SvelteSet } from 'svelte/reactivity';

	// Project-scoped: with no project open, bounce to the selector. Wait for the
	// reload-resume to settle first (`resuming`) — otherwise a hard reload bounces
	// home while the store is still restoring the project's id from localStorage.
	$effect(() => {
		if (!projectStore.resuming && !projectStore.id) goto('/');
	});

	const projectId = () => projectStore.id;
	const analysisState = analysisStateQuery(projectId);
	const listing = projectIndicatorsQuery(projectId);
	const analysis = $derived(analysisState.data);

	// --- run trigger + progress -------------------------------------------
	// The run is tracked GLOBALLY (activeRun store): the compute runs in a
	// background worker, the top-bar badge follows it on every route, and
	// returning here re-attaches to live progress (it never "stops" on
	// navigation). We read the tracked run id from the store, falling back to the
	// just-finished run so terminal failure detail still shows after the badge
	// clears. Completion-driven query invalidation lives in the app shell.
	let posting = $state(false);
	let runError = $state<string | null>(null);
	// Armed only after Compute launches an INGEST (apply): when that apply succeeds,
	// advance once more so the reconciler launches the indicator compute. Bounds the
	// client loop to the apply→indicators handoff (an indicator run has no follow-up).
	let awaitingNext = $state(false);

	// Compute drives the canonical runs (apply → ingest, indicator_only → compute).
	// Follow either kind so this page shows live progress + failure detail through
	// both phases of a reconcile (the run is the project's, scoped per-project).
	const FOLLOWED = new Set(['apply', 'indicator_only']);
	const runId = $derived(
		activeRun.running && activeRun.kind && FOLLOWED.has(activeRun.kind)
			? activeRun.runId
			: activeRun.lastFinished &&
				  activeRun.lastFinished.projectId === projectStore.id &&
				  FOLLOWED.has(activeRun.lastFinished.kind)
				? activeRun.lastFinished.runId
				: null
	);

	// The kind of run this page is currently following (running, else last finished).
	const followedKind = $derived(
		activeRun.running && activeRun.kind && FOLLOWED.has(activeRun.kind)
			? activeRun.kind
			: activeRun.lastFinished &&
				  activeRun.lastFinished.projectId === projectStore.id &&
				  FOLLOWED.has(activeRun.lastFinished.kind)
				? activeRun.lastFinished.kind
				: null
	);
	// Failure/interrupt detail is INDICATOR-specific. An ingest (apply) failure —
	// whether from this page's reconcile or from Explore — surfaces via the global
	// toast + Explore's rich build-failure view, not as "some indicators failed".
	const followingIndicator = $derived(followedKind === 'indicator_only');

	const progress = runProgressQuery(() => runId);
	const progressStatus = $derived(progress.data?.status ?? null);
	const progressError = $derived(progress.data?.error ?? null);
	const progressTerminal = $derived(!!progressStatus && RUN_TERMINAL.has(progressStatus));
	const runInterrupted = $derived(
		followingIndicator &&
			progressTerminal &&
			progressStatus === 'failed' &&
			progressError === 'orphaned'
	);
	// Any run in flight disables the Compute action (can't start a second run).
	const running = $derived(posting || activeRun.running);
	// The in-place pill shows through both phases; activeRun.label adapts the text
	// ("Building map data" during the ingest, "Computing indicators" during compute).
	const indicatorComputing = $derived(
		activeRun.running && !!activeRun.kind && FOLLOWED.has(activeRun.kind)
	);
	// The catalog count reflects indicator computation specifically (0/N during an
	// ingest, which produces no indicator results yet).
	const indicatorRunning = $derived(activeRun.kind === 'indicator_only' && activeRun.running);

	// Failing steps of the finished INDICATOR run (terminal failed/partial only).
	const failedRunId = $derived(
		followingIndicator &&
			runId &&
			progressTerminal &&
			progressStatus !== 'succeeded' &&
			!runInterrupted
			? runId
			: null
	);
	const failures = runFailuresQuery(() => failedRunId);
	const failedSteps = $derived(failures.data ?? []);

	// Reconcile the project one step toward `current`: the server launches the single
	// next run (ingest if map layers are stale, else compute) and tells us which kind.
	async function reconcile() {
		runError = null;
		// Go OPTIMISTIC (instant "Computing…" pill, synchronously before the POST) only
		// when the freshness oracle predicts a run will actually launch. If the project is
		// already current there is nothing to reconcile — flipping to the pill and snapping
		// back the instant the server returns "nothing to launch" IS the flicker. So when
		// nothing is predicted, confirm QUIETLY: `posting` disables the button for the fast
		// no-op round-trip but no longer drives the pill (only `activeRun` does). The
		// server's reply is authoritative either way (track()/clear() below).
		if (analysisNeedsUpdate(analysis)) {
			const optimisticKind = analysis?.map_layers.status === 'current' ? 'indicator_only' : 'apply';
			activeRun.begin(optimisticKind, projectStore.id);
		}
		posting = true;
		try {
			const { data, error } = await reconcileAnalysis(projectStore.id, projectStore.config);
			if (error || !data) {
				activeRun.clear(); // roll back the optimistic state
				runError = problemMessage(error);
				awaitingNext = false;
				return;
			}
			const {
				run_id,
				run_kind,
				status: analysisStatus
			} = data as {
				run_id: string | null;
				run_kind: 'apply' | 'indicator_only' | null;
				status: string;
			};
			if (run_id && run_kind) {
				// Swap the optimistic state for the real run (badge + toast + survives nav).
				activeRun.track(run_id, run_kind, projectStore.id);
				// An ingest has a follow-up (indicators); a compute is the terminal step.
				awaitingNext = run_kind === 'apply';
			} else {
				// Nothing was launched — roll back the optimistic running state AND tell the
				// user why. Without this, clicking Compute on an already-current (or
				// config-incomplete) project read as a dead button: no run, no message.
				activeRun.clear();
				awaitingNext = false;
				if (analysisStatus === 'incomplete') {
					toast.warning('Finish the project setup before computing indicators.');
				} else {
					toast.success('Indicators are already up to date.');
				}
			}
		} finally {
			posting = false;
		}
	}

	const compute = reconcile;

	// Convergence: once the ingest we launched finishes successfully, advance once more
	// so the reconciler computes indicators. Fires at most once (awaitingNext disarms).
	$effect(() => {
		if (!awaitingNext || !progressTerminal) return;
		awaitingNext = false;
		if (progressStatus === 'succeeded' || progressStatus === 'partial_success') {
			void reconcile();
		}
	});

	// Family cards default to EXPANDED; this set tracks which the user has collapsed.
	const collapsed = new SvelteSet<string>();
	function toggle(key: string) {
		if (collapsed.has(key)) collapsed.delete(key);
		else collapsed.add(key);
	}

	// Reset local state when the open project changes (all cards re-expand). The
	// tracked run id comes from the global store, which re-attaches per project.
	let lastProjectId: string | null = null;
	$effect(() => {
		const id = projectStore.id;
		if (id === lastProjectId) return;
		lastProjectId = id;
		posting = false;
		awaitingNext = false;
		runError = null;
		collapsed.clear();
	});

	// Surface "Compute indicators" in the app top bar (the `pageActions` snippet
	// closes over `running`/`listing` so its disabled state stays live).
	$effect(() => {
		topbar.set(pageActions);
		return () => topbar.clear();
	});

	// --- presentation: merge pairs → logical indicators → family groups ----

	// Per-slug task status overlay for the transient running/pending row states.
	// `computed` itself comes from the live-polled catalog (projectIndicatorsQuery
	// refetches via MVCC during a run), so this only drives in-flight states; null
	// when idle so finished rows read their persisted computed status.
	const live = $derived(running ? liveFromSteps(progress.data?.steps) : null);
	// From the instant Compute is clicked until the first task status arrives, show a
	// "Starting…" state. `indicatorComputing` is set synchronously by compute() and is
	// read in THIS component, so this flips the render immediately on click — covering
	// the cold-start gap where there's no live data to show yet.
	const starting = $derived(indicatorComputing && !live);

	const indicatorItems = $derived(listing.data?.items ?? []);
	// Stale reset, DERIVED from the shared analysis-state oracle (same source the
	// banner + Results page read) — never by wiping the project-indicators cache
	// (Results paints from that same cache and must keep its prior values visible).
	// When the indicators verdict is stale/missing and no run is in flight, present
	// every row as not-computed so the catalog reads 0/N with cleared timestamps.
	const indicatorsStale = $derived(
		!running &&
			(analysis?.indicators.status === 'stale' || analysis?.indicators.status === 'missing')
	);
	const displayItems = $derived(
		indicatorsStale
			? indicatorItems.map((it) => ({
					...it,
					computed: false,
					result_set_id: null,
					completed_at: null
				}))
			: indicatorItems
	);
	const groups = $derived(groupByFamily(displayItems));
	// Headline count via the shared definition — so this bar, the inline pill, and
	// the global badge all compute "computed/total" identically.
	const progressCount = $derived(
		runProgressCount({
			kind: 'indicator_only',
			items: displayItems,
			live,
			running: indicatorRunning
		})
	);
	const computedCount = $derived(progressCount.count);
	const total = $derived(progressCount.total);
	const overallPct = $derived(total ? Math.round((computedCount / total) * 100) : 0);
</script>

<svelte:head><title>GHSCI — Indicators</title></svelte:head>

{#snippet pageActions()}
	{#if indicatorComputing}
		<!-- The SAME pill the global badge uses (RunIndicator), in place — so the
			 indicator looks identical here and on every other route. The badge is
			 suppressed on this route, so there's no duplicate. -->
		<RunIndicator label={activeRun.label} done={computedCount} {total} />
	{:else}
		<Button class="gap-2" onclick={compute} disabled={running || listing.isPending}>
			<Calculator class="size-4" />
			Compute indicators
		</Button>
	{/if}
{/snippet}

<div class="mx-auto flex max-w-6xl flex-col gap-6 px-6 pt-8 pb-20">
	{#if runError}
		<div
			class="border-destructive/40 bg-destructive/10 text-destructive rounded-lg border px-4 py-3 text-sm"
			role="alert"
		>
			{runError}
		</div>
	{:else if analysis?.overall_status === 'stale'}
		<div
			class="border-amber-500/30 bg-amber-500/10 rounded-lg border px-4 py-3 text-sm"
			role="status"
		>
			<p class="text-foreground font-medium">Indicators need updating.</p>
			<p class="text-muted-foreground mt-1">
				Settings changed. Compute indicators to rebuild map layers and recompute results.
			</p>
		</div>
	{:else if runInterrupted}
		<div class="bg-card text-card-foreground rounded-lg border px-4 py-3 text-sm" role="status">
			<p class="font-medium">Indicator computation was interrupted.</p>
			<p class="text-muted-foreground mt-1">
				Run it again to resume. Results that already finished will be reused.
			</p>
		</div>
	{:else if failedSteps.length > 0}
		<div
			class="border-destructive/40 bg-destructive/10 text-destructive space-y-1 rounded-lg border px-4 py-3 text-sm"
			role="alert"
		>
			<p class="font-medium">Some indicators failed:</p>
			<ul class="list-inside list-disc">
				{#each failedSteps as f (f.step)}
					<li><span class="font-mono">{f.step}</span> — {f.error}</li>
				{/each}
			</ul>
		</div>
	{/if}

	{#if listing.isPending}
		<LoadingState size="inline" message="Loading indicator catalog…" />
	{:else if listing.isError}
		<p class="text-destructive text-sm">
			{problemMessage(listing.error, 'Could not load indicators.')}
		</p>
	{:else if listing.data}
		<!-- The catalog ALWAYS renders — it is the registered-indicator list, never
			 gated on project state. A fresh/stale project simply reads 0/N (computed
			 status is reset above), with the Compute action building data as needed. -->
		<!-- Overall progress summary -->
		<div class="bg-card text-card-foreground rounded-xl border p-5 shadow-sm">
			<div class="flex items-center justify-between gap-4">
				<div>
					{#if starting}
						<div class="flex items-center gap-2">
							<Spinner class="size-4" aria-hidden="true" />
							<span class="text-lg font-semibold">{activeRun.label}…</span>
						</div>
					{:else}
						<div class="flex items-baseline gap-2">
							<span class="text-2xl font-bold tabular-nums">{computedCount}</span>
							<span class="text-muted-foreground text-sm">/ {total} indicators computed</span>
						</div>
						<p class="text-muted-foreground mt-0.5 text-xs">
							Travel mode: {listing.data.network_mode}
						</p>
					{/if}
				</div>
			</div>
			<Progress class="mt-3 h-2" variant="success" value={starting ? null : overallPct} />
		</div>

		<!-- Family sections -->
		<div class="flex flex-col gap-4">
			{#each groups as g (g.key)}
				<IndicatorFamilySection
					group={g}
					collapsed={collapsed.has(g.key)}
					{running}
					{live}
					onToggle={() => toggle(g.key)}
				/>
			{/each}
		</div>
	{/if}
</div>
