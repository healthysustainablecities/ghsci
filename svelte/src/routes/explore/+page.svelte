<script lang="ts">
	// Explore: a project-scoped map of the pipeline's produced layers, and the
	// single place the pipeline runs. Opening this page builds on demand — when
	// the data is missing (`empty`) or the config changed since it was built
	// (`stale`), it auto-applies; when it's `fresh` it just shows the map. The
	// freshness verdict (`data_state`) is computed server-side; this view only
	// renders it and fires the build. No manual "Apply" button.
	import { browser } from '$app/environment';
	import { goto } from '$app/navigation';
	import { Check, CircleDashed, RotateCw, X } from '@lucide/svelte';
	import { useQueryClient } from '@tanstack/svelte-query';
	import { triggerProjectApply } from '$lib/api/assets';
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
		runFailuresQuery,
		RUN_TERMINAL,
		type LayerManifestEntry
	} from '$lib/api/layers';
	import { aoiBounds } from '$lib/components/map/aoi';
	import { runProgressCount } from '$lib/api/runProgress';
	import BuildActions from '$lib/components/explore/BuildActions.svelte';
	import { stepDescription } from '$lib/components/explore/pipelineSteps';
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
	// Guards the auto-build to once per mount (re-armed by SvelteKit remount on
	// navigation, and by a project switch). Prevents an apply that 400s — which
	// leaves data_state unchanged — from re-firing in a loop.
	let autoFired = $state(false);
	let notified: string | null = null;

	const m = $derived(manifest.data);
	const dataState = $derived(m?.data_state ?? null);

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

	// On a failed build, fetch the failing steps so the UI can name which step
	// failed and why (only the last run, only in the failed state — not polled).
	const failedRunId = $derived(dataState === 'failed' ? (m?.last_run?.run_id ?? null) : null);
	const failures = runFailuresQuery(() => failedRunId);
	const failedSteps = $derived(failures.data ?? []);
	const summaryFailure = $derived(
		applyError ?? m?.last_run?.error ?? 'The last build did not complete.'
	);
	const firstFailureError = $derived(failedSteps[0]?.error ?? summaryFailure);

	function isMissingGtfsDate(error: string | null | undefined): boolean {
		return !!error && /GTFS.+representative_date|representative service date/i.test(error);
	}

	function friendlyFailure(error: string): string {
		if (isMissingGtfsDate(error)) {
			return 'Public transport is missing a representative service date. Choose a typical service day in Public transport settings, then retry the build.';
		}
		return error;
	}

	function failureSettingsHref(error: string | null | undefined): string {
		return isMissingGtfsDate(error) ? '/settings/gtfs' : '/settings/general';
	}

	function failureSettingsLabel(error: string | null | undefined): string {
		return isMissingGtfsDate(error) ? 'Edit public transport' : 'Edit configuration';
	}

	// Actively building: posting the apply, our run is non-terminal, or the server
	// says empty/stale/building (an auto-build is imminent or running). Suppressed
	// once the last trigger surfaced an error, so those states show instead.
	const building = $derived(
		!incompleteMsg &&
			!applyError &&
			(posting ||
				(!!runId && !progressTerminal) ||
				['running', 'missing', 'stale'].includes(dataState ?? ''))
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
		autoFired = false;
		notified = null;
	});

	// Auto-build when the map is missing or stale. data_state is the single source
	// of truth: empty/stale ⇒ "current config not built yet". Set the guard
	// synchronously before the async POST so it fires exactly once.
	$effect(() => {
		if (!browser || !m || manifest.isError) return;
		if (
			(dataState === 'missing' || dataState === 'stale') &&
			!autoFired &&
			!posting &&
			runId === null
		) {
			autoFired = true;
			void triggerApply();
		}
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
			<BuildActions onRebuild={() => triggerApply()} onRefreshSources={() => triggerApply(true)} />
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
					Building map data{#if currentStep}&nbsp;— {currentStep}{/if}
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
	{:else if applyError || dataState === 'failed'}
		<div class="flex h-full flex-col items-center justify-center gap-3 px-6 text-center">
			<p class="text-destructive max-w-md text-sm font-medium">Build failed</p>
			<!-- Show the per-step detail when we have it (friendly label + reason), else a
					single summary line — never both, so the message isn't duplicated. -->
			{#if failedSteps.length > 0}
				<ul
					class="bg-muted/30 max-h-48 w-full max-w-md space-y-2 overflow-auto rounded-lg border p-3 text-left"
				>
					{#each failedSteps as f (f.step + f.error)}
						<li class="text-xs">
							<span class="text-destructive font-medium capitalize">{f.step}</span>
							<span class="text-muted-foreground block font-mono break-words whitespace-pre-wrap">
								{friendlyFailure(f.error)}
							</span>
						</li>
					{/each}
				</ul>
			{:else}
				<p class="text-muted-foreground max-w-md text-xs">
					{friendlyFailure(summaryFailure)}
				</p>
			{/if}
			<div class="flex items-center gap-3">
				<Button size="sm" onclick={() => triggerApply()} class="gap-1.5">
					<RotateCw class="size-3.5" /> Retry
				</Button>
				<a
					href={failureSettingsHref(firstFailureError)}
					class="text-muted-foreground text-xs underline"
				>
					{failureSettingsLabel(firstFailureError)}
				</a>
			</div>
		</div>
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
