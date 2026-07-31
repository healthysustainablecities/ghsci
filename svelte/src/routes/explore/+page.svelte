<script lang="ts">
	// Explore: a project-scoped map of the pipeline's produced layers, and the
	// place the analysis is launched from.
	//
	// Opening this page NEVER starts work. It used to: a mount effect fired
	// `POST /apply` whenever the data was missing or stale, so "show me the map"
	// silently began a ~15-minute job. Per RFC 9110 §9.2.1 a navigation is a safe,
	// read-only request; the run is now an explicit action the user takes, and the
	// freshness verdict (`data_state` / analysis state) only decides which label
	// that action carries.
	import { goto } from '$app/navigation';
	import { Check, CircleDashed, RotateCw, X } from '@lucide/svelte';
	import { useQueryClient } from '@tanstack/svelte-query';
	import { api } from '$lib/api/client';
	import { triggerProjectApply } from '$lib/api/assets';
	import { analysisStateQuery } from '$lib/api/analysis';
	import { advanceProject } from '$lib/api/advanceProject';
	import { queryKeys } from '$lib/api/queryKeys';
	import { problemMessage } from '$lib/api/submit';
	import { projectStore } from '$lib/stores/project.svelte';
	import { topbar } from '$lib/stores/topbar.svelte';
	import { activeRun } from '$lib/stores/activeRun.svelte';
	import { loadLayerVisibility, saveLayerVisibility } from '$lib/stores/exploreLayerVisibility';
	import { Button } from '$lib/components/ui/button';
	import { LoadingState } from '$lib/components/ui/loading-state';
	import { Spinner } from '$lib/components/ui/spinner';
	import {
		layerGeojsonQuery,
		layersManifestQuery,
		runProgressQuery,
		RUN_TERMINAL,
		type LayerManifestEntry
	} from '$lib/api/layers';
	import {
		failurePresentation,
		runDiagnosticsQuery,
		technicalDetails,
		type FailedStep
	} from '$lib/api/diagnostics';
	import { ConfirmDialog } from '$lib/components/ui/confirm-dialog';
	import { aoiBounds } from '$lib/components/map/aoi';
	import { runProgressCount } from '$lib/api/runProgress';
	import BuildActions from '$lib/components/explore/BuildActions.svelte';
	import {
		roleFromNodeRef,
		stepDescription,
		stepLabel
	} from '$lib/components/explore/pipelineSteps';
	import GraduatedLegend from '$lib/components/explore/GraduatedLegend.svelte';
	import LayerMap from '$lib/components/explore/LayerMap.svelte';
	import LayerPanel from '$lib/components/explore/LayerPanel.svelte';
	import {
		attrLabel,
		buildChoroplethScale,
		displayedValues,
		resolveDisplayCutoff
	} from '$lib/components/explore/layerCatalog';
	import { prefsStore } from '$lib/stores/preferences.svelte';

	// Task statuses that count as "this step is finished".
	const STEP_DONE = new Set(['succeeded', 'failed', 'skipped', 'cancelled']);

	type VisibleLayer = LayerManifestEntry & { visible: boolean };

	// Project-scoped: with no project open, bounce to the selector. Wait for the
	// reload-resume to settle first (`resuming`) — otherwise a hard reload bounces
	// home while the store is still restoring the project's id from localStorage.
	$effect(() => {
		if (!projectStore.resuming && !projectStore.id) goto('/');
	});

	// Surface Rebuild / Fresh-data in the app top bar (the snippet closes over
	// `m`/`building` so it shows only when there's data and no build running).
	$effect(() => {
		topbar.set(pageActions);
		return () => topbar.clear();
	});

	const projectId = () => projectStore.id;
	const manifest = layersManifestQuery(projectId);
	// The map frames the BUFFERED footprint (Explore draws the buffer halo).
	// Derive its bounds from the same `region` GeoJSON the AOI layer draws (shared
	// TanStack key → one fetch), gated until the project has built data.
	const regionLayer = layerGeojsonQuery(
		projectId,
		() => 'region',
		() => !!manifest.data?.has_data
	);
	const regionBbox = $derived(aoiBounds(regionLayer.data, true));
	const qc = useQueryClient();

	// --- apply trigger + run progress -------------------------------------
	let runId = $state<string | null>(null);
	let posting = $state(false);
	let applyError = $state<string | null>(null);
	let incompleteMsg = $state<string | null>(null);
	let notified: string | null = null;

	const m = $derived(manifest.data);
	const dataState = $derived(m?.data_state ?? null);

	// One command, one label. `overall_status` already folds the ingest and
	// compute phases into a single verdict with the right precedence, so the
	// button never has to mention which half of the pipeline runs next.
	const analysisState = analysisStateQuery(projectId);
	const analysis = $derived(analysisState.data);
	const runLabel = $derived(
		analysis?.overall_status === 'failed'
			? 'Run again'
			: analysis?.overall_status === 'stale'
				? 'Update analysis'
				: analysis?.overall_status === 'current'
					? 'Re-run analysis'
					: 'Run analysis'
	);

	// While building, follow the in-flight run — ours if we started it, else the
	// one the manifest reports (a build kicked off elsewhere).
	const activeRunId = $derived(
		runId ?? (dataState === 'running' ? (m?.last_run?.run_id ?? null) : null)
	);
	const progress = runProgressQuery(() => activeRunId);
	const progressStatus = $derived(progress.data?.status ?? null);
	const progressTerminal = $derived(!!progressStatus && RUN_TERMINAL.has(progressStatus));
	const counts = $derived(progress.data?.task_counts ?? null);
	const currentStep = $derived(progress.data?.currentStep ?? null);
	// Ordered per-step checklist (region → … → accessibility) for the build view.
	const steps = $derived(progress.data?.steps ?? []);
	// Build progress via the shared definition (apply → terminal task steps).
	const applyProgress = $derived(runProgressCount({ kind: 'apply', taskCounts: counts }));
	const doneCount = $derived(applyProgress.count);
	// Total to show: prefer the run's planned task count; fall back to the steps
	// we can see (the task list lands a beat after the run row).
	const totalSteps = $derived(counts ? applyProgress.total : steps.length);

	// On a failed build, fetch the run's diagnostics: each failed step already
	// joined to the incident that explains it, plus the root cause. Not polled —
	// a run with diagnostics is terminal. Replaces deriving failures from the
	// task list, whose only failure detail was a raw exception string.
	const failedRunId = $derived(dataState === 'failed' ? (m?.last_run?.run_id ?? null) : null);
	const diagnostics = runDiagnosticsQuery(() => failedRunId);
	const failedSteps = $derived(diagnostics.data?.failed_steps ?? []);
	const rootIncident = $derived(diagnostics.data?.root_incident ?? null);
	const summaryFailure = $derived(
		applyError ?? m?.last_run?.error ?? 'The last build did not complete.'
	);
	// When one shared cause took down every step (a worker crash, a storage
	// fatal), show it ONCE rather than repeating the same paragraph per step.
	const sharedCause = $derived(
		failedSteps.length > 0 && failedSteps.every((s) => s.from_run_root) ? failedSteps[0] : null
	);
	const shownSteps = $derived(sharedCause ? [sharedCause] : failedSteps);
	// The primary action is the most restrictive one any failed step demands: a
	// single invalidated step means the whole run's answer is "rebuild", never
	// "retry", regardless of what its siblings reported.
	const primary = $derived(
		failedSteps.find((s) => s.database_invalidated) ??
			failedSteps.find((s) => !failurePresentation(s).showRetry) ??
			failedSteps[0] ??
			null
	);
	const primaryPresentation = $derived(primary ? failurePresentation(primary) : null);
	const showRetry = $derived(primaryPresentation ? primaryPresentation.showRetry : true);
	const showRebuild = $derived(primaryPresentation?.showRebuild ?? false);
	let rebuildOpen = $state(false);
	let rebuilding = $state(false);
	let detailsOpen = $state(false);

	function stepName(step: FailedStep): string {
		return stepLabel(roleFromNodeRef(step.node_ref));
	}

	function isMissingGtfsDate(error: string | null | undefined): boolean {
		return !!error && /GTFS.+representative_date|representative service date/i.test(error);
	}

	// The one message-level special case worth keeping: a missing GTFS
	// representative date is common, self-inflicted and precisely fixable, and
	// the raw error does not say where to fix it.
	function friendlyFailure(error: string): string {
		if (isMissingGtfsDate(error)) {
			return 'Public transport is missing a representative service date. Choose a typical service day in Public transport settings, then retry the build.';
		}
		return error;
	}

	function stepMessage(step: FailedStep): string {
		return friendlyFailure(step.user_message || step.technical_summary || 'This step failed.');
	}

	const firstFailureError = $derived(
		primary ? primary.technical_summary || primary.user_message : summaryFailure
	);

	function failureSettingsHref(error: string | null | undefined): string {
		return isMissingGtfsDate(error) ? '/settings/gtfs' : '/settings/general';
	}

	function failureSettingsLabel(error: string | null | undefined): string {
		return isMissingGtfsDate(error) ? 'Edit public transport' : 'Edit configuration';
	}

	// Rebuild: destroys derived data + run history, keeps the project, its
	// configuration, snapshots and incidents. Confirmed, because it is not
	// undoable — and then re-applies, since an emptied project with no build is
	// not a state anyone wants to be left in.
	async function rebuildProjectData() {
		if (!projectStore.id) return;
		rebuilding = true;
		try {
			const { error } = await api.POST('/api/v1/projects/{project_id}/reset', {
				params: { path: { project_id: projectStore.id } }
			});
			if (error) throw new Error(problemMessage(error));
			await qc.invalidateQueries({ queryKey: queryKeys.layersAll() });
			await triggerApply();
		} catch (err) {
			applyError = err instanceof Error ? err.message : String(err);
		} finally {
			rebuilding = false;
		}
	}

	// Actively building: posting the launch, our run is non-terminal, or the server
	// says a build is running. `missing`/`stale` are deliberately NOT here — they
	// used to be, because a build was imminent by construction; with no auto-fire
	// they mean "waiting for the user", which is a different screen.
	const building = $derived(
		!incompleteMsg &&
			!applyError &&
			(posting || (!!runId && !progressTerminal) || dataState === 'running')
	);

	// Nothing to show and nothing running: the map has never been built, or was
	// built under settings that have since changed. Either way the page offers the
	// run rather than starting it.
	const awaitingRun = $derived(
		!building &&
			!incompleteMsg &&
			!applyError &&
			dataState !== 'failed' &&
			(dataState === 'missing' || (dataState === 'stale' && !m?.has_data))
	);

	// A non-ingest run (indicators/report) holds the project DB. It doesn't touch the
	// map, so Explore keeps showing the map; this flag only drives the geometry
	// refetch once the lock clears (a fresh-nav read during the compute may 409).
	const computeRunning = $derived(!!m?.compute_running);

	// ``refresh`` = the 'fresh data' bust: re-download / re-compute every cached
	// source (pull the latest upstream snapshot) instead of reusing the cache.
	async function triggerApply(refresh = false) {
		// Reset error + terminal-notified guard so a rebuild re-invalidates.
		applyError = null;
		incompleteMsg = null;
		notified = null;
		runId = null;
		posting = true;
		try {
			const { data, error, response } = await triggerProjectApply(
				projectStore.id,
				projectStore.config,
				{
					refresh
				}
			);
			if (error || !data) {
				if (response?.status === 400) incompleteMsg = problemMessage(error);
				else applyError = problemMessage(error);
				return;
			}
			runId = (data as { run_id: string }).run_id;
			// Register with the global tracker so the top-bar badge + completion
			// toast cover applies too (Explore's own building UI is unchanged).
			activeRun.track(runId, 'apply', projectStore.id);
		} finally {
			posting = false;
		}
	}

	// The explicit run. Goes through the SHARED reconciler (`advanceProject` →
	// `POST /analysis/run`), not `POST /apply` directly, so the server picks the
	// phase and this button means the same thing as the one on the dashboard.
	// `triggerApply` stays for Rebuild / Fresh data, which are cache-bust and
	// reset intents the reconciler deliberately cannot express.
	// The primary button. When the verdict says work is needed the reconciler
	// decides the phase; when everything is already current the same button means
	// "do it again anyway", which `advanceProject` would refuse as a no-op — so it
	// falls through to a forced re-ingest. Same word either way: analysis.
	async function runPrimary() {
		if (analysis && analysis.overall_status === 'current') {
			await triggerApply();
			return;
		}
		await runAnalysis();
	}

	async function runAnalysis() {
		if (posting) return;
		applyError = null;
		incompleteMsg = null;
		notified = null;
		runId = null;
		posting = true;
		try {
			const r = await advanceProject(projectStore.id, projectStore.config, analysis);
			if (!r.ok) {
				applyError = r.message;
				return;
			}
			if (r.started) {
				// Adopt the tracked run so the per-step checklist follows it.
				runId = activeRun.runId;
				return;
			}
			if (r.reason === 'incomplete') incompleteMsg = 'Finish the project setup first.';
		} finally {
			posting = false;
		}
	}

	// Reset local state when the open project changes (belt-and-suspenders; a
	// route remount already clears it on navigation).
	let lastProjectId: string | null = null;
	$effect(() => {
		const id = projectStore.id;
		if (id === lastProjectId) return;
		lastProjectId = id;
		layers = [];
		seededKey = null;
		runId = null;
		posting = false;
		applyError = null;
		incompleteMsg = null;
		notified = null;
	});

	// On any terminal run, refresh the map with whatever it produced (a
	// partial_success still writes region/grid). The manifest's data_state/version
	// then reflect the result.
	$effect(() => {
		// Dedup on activeRunId (not runId): a build started elsewhere has runId=null
		// but a non-null activeRunId from the manifest — it must invalidate too.
		if (progressTerminal && notified !== activeRunId) {
			notified = activeRunId;
			qc.invalidateQueries({ queryKey: queryKeys.layers(projectStore.id) });
			// Region geometry (and its derived AOI bounds) may have changed.
			qc.invalidateQueries({ queryKey: queryKeys.layerGeojsonForProject(projectStore.id) });
		}
	});

	// When a compute finishes (compute_running true→false), any geometry that 409'd
	// while the DB was locked (a fresh navigation mid-compute) is now readable —
	// refetch it so the overlay fills in without a manual reload.
	let prevComputeRunning = false;
	$effect(() => {
		const running = computeRunning;
		if (prevComputeRunning && !running) {
			qc.invalidateQueries({ queryKey: queryKeys.layerGeojsonForProject(projectStore.id) });
		}
		prevComputeRunning = running;
	});

	// Working layer list = manifest + a `visible` flag the panel toggles. Re-seeded
	// per (project, version): a plain refetch keeps the user's toggles, but a switch
	// or a rebuild (new version) re-seeds so the panel matches the live data —
	// applying the user's persisted show/hide selection (by stable type_slug), with
	// default_visible as the fallback for layers that have no saved choice yet.
	let layers = $state<VisibleLayer[]>([]);
	let seededKey: string | null = null;
	$effect(() => {
		if (!m || !m.has_data) return;
		const key = `${projectStore.id}:${m.version}`;
		if (seededKey === key) return;
		const saved = loadLayerVisibility(projectStore.id);
		layers = m.layers.map((entry) => ({
			...entry,
			visible: saved[entry.type_slug] ?? entry.default_visible
		}));
		seededKey = key;
	});

	// Persist the selection (per project) whenever a toggle changes it. Gated on
	// the seed being current so a project switch can't write the previous project's
	// layers under the new id, and so it never runs before the seed populates layers.
	$effect(() => {
		// Build the snapshot FIRST so this effect unconditionally depends on every
		// layer's `visible` flag. If the early-return gate ran before this read, then
		// on any run where it short-circuits the effect would drop its `layers`
		// dependency and silently stop persisting subsequent toggles (a Svelte-5
		// conditional-dependency footgun). The gate below only decides whether to write.
		const snapshot = Object.fromEntries(layers.map((l) => [l.type_slug, l.visible]));
		if (!m || layers.length === 0 || seededKey !== `${projectStore.id}:${m.version}`) return;
		saveLayerVisibility(projectStore.id, snapshot);
	});

	const visibleLayerCount = $derived(layers.filter((layer) => layer.visible).length);
	const visibleChoroplethLayer = $derived(
		layers.find((layer) => layer.visible && layer.choropleth_attribute && layer.choropleth_stats) ??
			null
	);
	const visibleChoroplethScale = $derived.by(() => {
		const layer = visibleChoroplethLayer;
		const stats = layer?.choropleth_stats;
		if (!layer || !stats) return null;
		// FILTER FIRST: the SAME resolved cutoff as the map, so the legend classifies
		// exactly the displayed cells (and its min/max track them). `buildChoroplethScale`
		// is filter-blind — it receives clean values and returns null for an empty
		// displayed domain, which hides the legend.
		const cutoff = resolveDisplayCutoff(layer, projectStore.config);
		const values = displayedValues(stats.percentiles, cutoff);
		return buildChoroplethScale(layer, prefsStore.prefs, values);
	});
	const visibleChoroplethLabel = $derived(
		visibleChoroplethLayer?.choropleth_stats
			? attrLabel(visibleChoroplethLayer.choropleth_stats.attribute)
			: ''
	);
</script>

<svelte:head><title>GHSCI — Explore</title></svelte:head>

{#snippet pageActions()}
	{#if m?.has_data && !building}
		<span data-tour="explore-build" class="contents">
			<BuildActions
				primaryLabel={runLabel}
				onPrimary={runPrimary}
				onRebuild={() => triggerApply()}
				onRefreshSources={() => triggerApply(true)}
			/>
		</span>
	{/if}
{/snippet}

<div class="relative h-full" data-tour="explore-map">
	{#if !projectStore.id}
		<!-- redirecting to the selector -->
	{:else if manifest.isPending}
		<LoadingState message="Loading layers…" />
	{:else if manifest.isError}
		<div class="text-destructive flex h-full items-center justify-center text-sm">
			Could not load layers. Is the backend running?
		</div>
	{:else if incompleteMsg || dataState === 'incomplete'}
		<div class="flex h-full flex-col items-center justify-center gap-3 px-6 text-center">
			<p class="text-muted-foreground max-w-md text-sm">
				Finish configuring your project to build the map.
			</p>
			{#if incompleteMsg}
				<p class="text-muted-foreground/80 max-w-md text-xs">{incompleteMsg}</p>
			{/if}
			<a href="/settings/general" class="text-foreground text-xs font-medium underline">
				Open Settings
			</a>
		</div>
	{:else if building}
		<div class="flex h-full flex-col items-center justify-center gap-5 px-6">
			<div class="flex flex-col items-center gap-2 text-center">
				<Spinner class="size-6 text-muted-foreground" aria-hidden="true" />
				<p class="text-foreground text-sm font-medium">
					Running analysis{#if currentStep}&nbsp;— {currentStep}{/if}
				</p>
				<p class="text-muted-foreground text-xs">
					{#if totalSteps > 0}
						<span class="tabular-nums">{doneCount} of {totalSteps} steps complete</span> ·
					{/if}
					updates automatically when it finishes
				</p>
			</div>

			{#if steps.length > 0}
				<!-- Per-step checklist: what each ingest stage does + its live status.
						 Done → check, running → spinner (highlighted), pending → dashed
						 circle, failed/cancelled → ✕. -->
				<ol class="bg-card w-full max-w-md space-y-1 rounded-lg border p-2 text-left">
					{#each steps as step (step.key)}
						{@const done = STEP_DONE.has(step.status)}
						{@const running = step.status === 'running'}
						{@const failed = step.status === 'failed' || step.status === 'cancelled'}
						<li
							class="flex items-start gap-3 rounded-md px-2 py-1.5 {running ? 'bg-muted/60' : ''}"
						>
							<span class="mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center">
								{#if running}
									<Spinner class="size-3.5 text-foreground" aria-hidden="true" />
								{:else if failed}
									<X class="text-destructive size-4" />
								{:else if done}
									<Check class="size-4 text-emerald-500" />
								{:else}
									<CircleDashed class="text-muted-foreground/50 size-4" />
								{/if}
							</span>
							<span class="min-w-0 flex-1">
								<span
									class="block text-xs font-medium {running
										? 'text-foreground'
										: done
											? 'text-foreground/80'
											: 'text-muted-foreground'}"
								>
									{step.label}
								</span>
								{#if stepDescription(step.key)}
									<span class="text-muted-foreground/70 block text-xs">
										{stepDescription(step.key)}
									</span>
								{/if}
							</span>
						</li>
					{/each}
				</ol>
			{/if}
		</div>
	{:else if awaitingRun}
		<!-- Nothing built, nothing running. This screen exists because arriving here
				 used to START the work; now it offers it, and says what it costs before
				 the user commits ~15 minutes. -->
		<div class="flex h-full flex-col items-center justify-center gap-4 px-6 text-center">
			<div class="space-y-1.5">
				<p class="text-foreground text-sm font-medium">
					{dataState === 'stale' ? 'Settings changed since the last run' : 'No analysis yet'}
				</p>
				<p class="text-muted-foreground max-w-md text-xs">
					Running the analysis builds the input layers from your configured sources, computes the
					indicators, and publishes the results. It can take several minutes.
				</p>
			</div>
			<Button onclick={runAnalysis} disabled={posting}>{runLabel}</Button>
			<a href="/settings/general" class="text-muted-foreground text-xs underline">
				Review settings first
			</a>
		</div>
	{:else if applyError || dataState === 'failed'}
		<!-- One title, one explanation, one primary action. The raw exception is
				 NEVER rendered here — it lives in the collapsed technical panel, because
				 a DuckDB stack message beside a Retry button told users nothing and
				 invited an action that could not work. -->
		<div class="flex h-full flex-col items-center justify-center gap-3 px-6 text-center">
			<p class="text-destructive max-w-md text-sm font-medium">
				{primaryPresentation?.title ?? 'Build failed'}
			</p>
			{#if shownSteps.length > 0}
				<ul
					class="bg-muted/30 max-h-48 w-full max-w-md space-y-2 overflow-auto rounded-lg border p-3 text-left"
				>
					{#each shownSteps as f (f.task_id)}
						<li class="text-xs">
							{#if !sharedCause}
								<span class="text-destructive font-medium capitalize">{stepName(f)}</span>
							{/if}
							<span class="text-muted-foreground block break-words">{stepMessage(f)}</span>
						</li>
					{/each}
				</ul>
			{:else}
				<p class="text-muted-foreground max-w-md text-xs">
					{friendlyFailure(summaryFailure)}
				</p>
			{/if}

			<div class="flex items-center gap-3">
				{#if showRetry}
					<Button size="sm" onclick={() => triggerApply()} class="gap-1.5">
						<RotateCw class="size-3.5" /> Retry
					</Button>
				{/if}
				{#if showRebuild}
					<Button
						size="sm"
						variant="destructive"
						disabled={rebuilding}
						onclick={() => (rebuildOpen = true)}
						class="gap-1.5"
					>
						<RotateCw class="size-3.5" />
						{rebuilding ? 'Rebuilding…' : 'Rebuild project data'}
					</Button>
				{/if}
				{#if primaryPresentation?.action === 'settings' || !primaryPresentation}
					<a
						href={failureSettingsHref(firstFailureError)}
						class="text-muted-foreground text-xs underline"
					>
						{failureSettingsLabel(firstFailureError)}
					</a>
				{:else if primaryPresentation.action === 'operator'}
					<span class="text-muted-foreground text-xs">
						Contact your GHSCI operator with the details below.
					</span>
				{/if}
			</div>

			{#if primary}
				<!-- Disclosure, not the default view: an operator needs the incident id
						 and versions to act; a user needs neither to understand what happened. -->
				<details
					bind:open={detailsOpen}
					class="text-muted-foreground w-full max-w-md text-left text-xs"
				>
					<summary class="cursor-pointer select-none">Technical details</summary>
					<div class="bg-muted/30 mt-2 space-y-1 rounded-lg border p-3">
						{#each technicalDetails(primary, rootIncident) as line (line)}
							<p class="break-words">{line}</p>
						{/each}
						<Button
							size="sm"
							variant="ghost"
							class="mt-1 h-7 px-2"
							onclick={() =>
								navigator.clipboard?.writeText(technicalDetails(primary, rootIncident).join('\n'))}
						>
							Copy details
						</Button>
					</div>
				</details>
			{/if}
		</div>

		<ConfirmDialog
			bind:open={rebuildOpen}
			title="Rebuild project data?"
			description="Deletes this project's built data and its run history, then builds it again from your configuration. Your project, its configuration, saved snapshots and the incident record of this failure are all kept. This cannot be undone."
			confirmLabel="Rebuild"
			onconfirm={rebuildProjectData}
		/>
	{:else if m?.has_data}
		<!-- Indicator computation does NOT touch the map (it reads the same ingested
			 layers), so Explore just shows the map during a compute. The top-bar badge
			 is the sole indicator that indicators are running in the background. -->
		{#key `${projectStore.id}:${m?.version ?? 'unversioned'}`}
			<LayerMap
				projectId={projectStore.id}
				{layers}
				bbox={regionBbox}
				regionLoading={regionLayer.isPending}
				version={m?.version ?? null}
			/>
		{/key}
		{#if layers.length > 0}
			<div data-tour="explore-layers" class="contents">
				<LayerPanel {layers} />
			</div>
			<div
				class="pointer-events-none absolute top-4 left-4 z-10 flex items-center gap-2 rounded-lg border border-white/15 bg-zinc-950/82 px-3 py-2 text-[11px] font-medium text-white/70 shadow-lg shadow-black/20 backdrop-blur"
				data-testid="explore-map-status"
			>
				<span class="inline-flex items-center gap-1.5 text-emerald-300">
					<span class="size-1.5 rounded-full bg-emerald-300"></span>
					Fresh
				</span>
				<span class="h-3 w-px bg-white/15"></span>
				<span class="tabular-nums">{visibleLayerCount}/{layers.length} layers</span>
			</div>
			{#if visibleChoroplethScale}
				<div
					class="pointer-events-none absolute bottom-4 left-4 z-10 w-56 rounded-lg border border-white/15 bg-zinc-950/82 p-3 text-white shadow-lg shadow-black/20 backdrop-blur"
					data-testid="explore-floating-legend"
				>
					<GraduatedLegend scale={visibleChoroplethScale} label={visibleChoroplethLabel} />
				</div>
			{/if}
		{/if}
	{:else}
		<div class="flex h-full flex-col items-center justify-center gap-3 px-6 text-center">
			<p class="text-muted-foreground max-w-md text-sm">
				The pipeline produced no mappable layers for this configuration.
			</p>
			<a href="/settings/general" class="text-muted-foreground text-xs underline">
				Edit configuration in Settings
			</a>
		</div>
	{/if}
</div>
