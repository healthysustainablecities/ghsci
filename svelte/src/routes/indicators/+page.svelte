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
	import { analysisStateQuery } from '$lib/api/analysis';
	import { advanceProject } from '$lib/api/advanceProject';
	import { projectIndicatorsQuery } from '$lib/api/indicators';
	import { RUN_TERMINAL, runFailuresQuery, runProgressQuery } from '$lib/api/layers';
	import { catalogMetricsQuery } from '$lib/api/metrics';
	import { liveFromSteps, runProgressCount } from '$lib/api/runProgress';
	import { problemMessage } from '$lib/api/submit';
	import IndicatorFamilySection from '$lib/components/indicators/IndicatorFamilySection.svelte';
	import { groupByMetricFamily } from '$lib/components/indicators/logical';
	import RunIndicator from '$lib/components/nav/RunIndicator.svelte';
	import { Button } from '$lib/components/ui/button';
	import { LoadingState } from '$lib/components/ui/loading-state';
	import { Progress } from '$lib/components/ui/progress';
	import { Spinner } from '$lib/components/ui/spinner';
	import { activeRun } from '$lib/stores/activeRun.svelte';
	import { projectStore } from '$lib/stores/project.svelte';
	import { topbar } from '$lib/stores/topbar.svelte';
	import { InlineMessage } from '$lib/components/ui/inline-message';
	import { Play } from '@lucide/svelte';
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
	// The catalog's metric-family projection (grains per metric) — joined to the
	// per-slug listing so each metric renders as ONE expandable row, not N rows.
	const metrics = catalogMetricsQuery();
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

	// Reconcile the project one step toward `current` via the shared launcher (the
	// optimistic-begin + track/clear mechanics live in advanceProject, used by the
	// dashboard too). This page keeps only its own extras: the inline error, the no-op
	// toasts, and the apply→indicator chaining (`awaitingNext`).
	async function reconcile() {
		runError = null;
		posting = true;
		try {
			const r = await advanceProject(projectStore.id, projectStore.config, analysis);
			if (!r.ok) {
				runError = r.message;
				awaitingNext = false;
				return;
			}
			if (r.started) {
				// An ingest has a follow-up (indicators); a compute is the terminal step.
				awaitingNext = r.started === 'apply';
				return;
			}
			// Nothing launched — tell the user why (else Compute reads as a dead button).
			awaitingNext = false;
			if (r.reason === 'incomplete') {
				toast.warning('Finish the project setup before computing indicators.');
			} else {
				toast.success('Indicators are already up to date.');
			}
		} finally {
			posting = false;
		}
	}

	const compute = reconcile;
	// Same label table as every other run affordance — the command is named for the
	// analysis, never for whichever internal phase happens to run next.
	const runLabel = $derived(
		analysis?.overall_status === 'failed'
			? 'Run again'
			: analysis?.overall_status === 'stale'
				? 'Update analysis'
				: analysis?.overall_status === 'current'
					? 'Re-run analysis'
					: 'Run analysis'
	);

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
	// Rows show what the catalog actually reports. There used to be a stale reset
	// here that rewrote every row to `computed: false` with a cleared timestamp
	// whenever the verdict went stale — so a one-parameter edit made the page read
	// "0 of 52" for results that were still stored and still renderable. The API
	// never claimed they were gone: `computed` comes from the deduped serving view
	// of succeeded result sets, independent of the config fingerprint. Staleness is
	// a property to MARK (the banner below), not a reason to erase the evidence.
	const displayItems = $derived(indicatorItems);
	const groups = $derived(groupByMetricFamily(metrics.data?.items ?? [], displayItems));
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
			<Play class="size-4" />
			{runLabel}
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
		<!-- Marks what is below as out of date; it does NOT hide it. The old copy also
			 named both internal pipeline phases ("rebuild map layers and recompute
			 results"), asking the user to understand the split that the single Run
			 analysis command exists to hide. -->
		<InlineMessage
			variant="warning"
			title="These results are out of date"
			description="Project settings changed since the last run. Run it again to refresh them."
		/>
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

	{#if listing.isPending || metrics.isPending}
		<LoadingState size="inline" message="Loading indicator catalog…" />
	{:else if listing.isError}
		<p class="text-destructive text-sm">
			{problemMessage(listing.error, 'Could not load indicators.')}
		</p>
	{:else if metrics.isError}
		<p class="text-destructive text-sm">
			{problemMessage(metrics.error, 'Could not load the indicator catalog.')}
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
