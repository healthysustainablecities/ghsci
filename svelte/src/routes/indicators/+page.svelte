<script lang="ts">
	// Indicators: the project's indicator catalog with computed status, and the
	// explicit "Compute indicators" action. Deliberately separate from Explore:
	// the map auto-builds INGESTED data (loaders only); indicator computation is
	// a heavier, user-triggered `indicator_only` run launched from this page.
	//
	// Presentation: indicators are grouped into collapsible family cards, and
	// modern↔legacy formula pairs are merged into one logical row (see
	// $lib/components/indicators/logical.ts) — the legacy-v0 variant is a parity
	// concern, surfaced only via the "Compare legacy" toggle, never a duplicate row.
	import { browser } from '$app/environment';
	import { goto } from '$app/navigation';
	import { SvelteSet } from 'svelte/reactivity';
	import { Calculator } from '@lucide/svelte';
	import { useQueryClient } from '@tanstack/svelte-query';
	import { problemMessage } from '$lib/api/submit';
	import { projectStore } from '$lib/stores/project.svelte';
	import { Button } from '$lib/components/ui/button';
	import { Switch } from '$lib/components/ui/switch';
	import { projectIndicatorsQuery, triggerIndicatorRun } from '$lib/api/indicators';
	import { runProgressQuery, runFailuresQuery, RUN_TERMINAL } from '$lib/api/layers';
	import IndicatorFamilySection from '$lib/components/indicators/IndicatorFamilySection.svelte';
	import {
		buildLogicalIndicators,
		groupByFamily,
		isComputed
	} from '$lib/components/indicators/logical';

	// Project-scoped: with no project open, bounce to the selector. Wait for the
	// reload-resume to settle first (`resuming`) — otherwise a hard reload bounces
	// home while the store is still restoring the project's id from localStorage.
	$effect(() => {
		if (!projectStore.resuming && !projectStore.id) goto('/');
	});

	const projectId = () => projectStore.id;
	const listing = projectIndicatorsQuery(projectId);
	const qc = useQueryClient();

	// --- run trigger + progress -------------------------------------------
	let runId = $state<string | null>(null);
	let posting = $state(false);
	let runError = $state<string | null>(null);
	let notified: string | null = null;

	const progress = runProgressQuery(() => runId);
	const progressStatus = $derived(
		(progress.data as { status?: string } | undefined)?.status ?? null
	);
	const progressTerminal = $derived(!!progressStatus && RUN_TERMINAL.has(progressStatus));
	const running = $derived(posting || (!!runId && !progressTerminal));
	const counts = $derived(
		(progress.data as { task_counts?: Record<string, number> } | undefined)?.task_counts ?? null
	);
	const currentStep = $derived(
		(progress.data as { currentStep?: string | null } | undefined)?.currentStep ?? null
	);
	const doneCount = $derived(
		counts ? counts.succeeded + counts.failed + counts.skipped + counts.cancelled : 0
	);

	// Failing steps of the finished run (terminal failed/partial only).
	const failedRunId = $derived(
		runId && progressTerminal && progressStatus !== 'succeeded' ? runId : null
	);
	const failures = runFailuresQuery(() => failedRunId);
	const failedSteps = $derived(
		(failures.data as Array<{ step: string; error: string }> | undefined) ?? []
	);

	async function compute() {
		runError = null;
		notified = null;
		runId = null;
		posting = true;
		try {
			const { data, error } = await triggerIndicatorRun(projectStore.id);
			if (error || !data) {
				runError = problemMessage(error);
				return;
			}
			runId = (data as { run_id: string }).run_id;
		} finally {
			posting = false;
		}
	}

	// On a terminal run, refresh the listing (computed badges) and the layers
	// manifest (it reported pipeline_running while the run held the project DB).
	$effect(() => {
		if (!browser) return;
		if (progressTerminal && notified !== runId) {
			notified = runId;
			qc.invalidateQueries({ queryKey: ['project-indicators', projectStore.id] });
			qc.invalidateQueries({ queryKey: ['layers', projectStore.id] });
		}
	});

	// Reset local state when the open project changes.
	let lastProjectId: string | null = null;
	$effect(() => {
		const id = projectStore.id;
		if (id === lastProjectId) return;
		lastProjectId = id;
		runId = null;
		posting = false;
		runError = null;
		notified = null;
	});

	// --- presentation: merge pairs → logical indicators → family groups ----
	let compareLegacy = $state(false);
	const collapsed = new SvelteSet<string>();

	function toggle(key: string) {
		if (collapsed.has(key)) collapsed.delete(key);
		else collapsed.add(key);
	}

	// Live per-slug task status from the in-flight run (slug → status). Lets the
	// counts/rows advance as indicators finish, since the listing endpoint 409s
	// while the run holds the project DB and can only be refetched once terminal.
	const liveSteps = $derived(
		(progress.data as { steps?: Array<{ key: string; status: string }> } | undefined)?.steps ?? []
	);
	const live = $derived(
		running && liveSteps.length ? new Map(liveSteps.map((s) => [s.key, s.status])) : null
	);

	const logical = $derived(buildLogicalIndicators(listing.data?.items ?? []));
	const groups = $derived(groupByFamily(logical));
	const computedCount = $derived(logical.filter((l) => isComputed(l.primary, live)).length);
	const total = $derived(logical.length);
	const overallPct = $derived(total ? Math.round((computedCount / total) * 100) : 0);
</script>

<svelte:head><title>GHSCI — Indicators</title></svelte:head>

<div class="mx-auto flex max-w-5xl flex-col gap-6 px-6 py-8">
	<header class="flex items-center justify-between">
		<div class="flex items-center gap-4">
			<a href="/" class="text-muted-foreground hover:text-foreground text-sm">&larr; Dashboard</a>
			<h1 class="text-lg font-bold tracking-tight">
				{projectStore.config.name || 'Indicators'}
			</h1>
		</div>
		<Button class="gap-2" onclick={compute} disabled={running || listing.isPending}>
			{#if running}
				<span
					class="h-3.5 w-3.5 animate-spin rounded-full border-2 border-current border-t-transparent"
				></span>
				Computing…
			{:else}
				<Calculator class="size-4" />
				Compute indicators
			{/if}
		</Button>
	</header>

	{#if running}
		<div class="bg-card text-card-foreground rounded-lg border px-4 py-3 text-sm">
			<p class="text-muted-foreground">
				Computing indicators{#if currentStep}&nbsp;— {currentStep}{/if}…
				{#if counts && counts.total > 0}<span class="tabular-nums"
						>· {doneCount}/{counts.total}</span
					>{/if}
			</p>
		</div>
	{:else if runError}
		<div
			class="border-destructive/40 bg-destructive/10 text-destructive rounded-lg border px-4 py-3 text-sm"
			role="alert"
		>
			{runError}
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
		<p class="text-muted-foreground text-sm">Loading indicator catalog…</p>
	{:else if listing.isError}
		<p class="text-destructive text-sm">
			{problemMessage(listing.error, 'Could not load indicators.')}
		</p>
	{:else if listing.data}
		{#if !listing.data.ingested}
			<div class="bg-card text-muted-foreground rounded-lg border px-4 py-3 text-sm">
				Nothing has been ingested yet — open
				<a href="/explore" class="text-foreground font-medium underline">Explore</a>
				to build the project data first, then compute indicators here.
			</div>
		{:else}
			<!-- Overall progress summary + parity toggle -->
			<div class="bg-card text-card-foreground rounded-xl border p-5 shadow-sm">
				<div class="flex items-center justify-between gap-4">
					<div>
						<div class="flex items-baseline gap-2">
							<span class="text-2xl font-bold tabular-nums">{computedCount}</span>
							<span class="text-muted-foreground text-sm">/ {total} indicators computed</span>
						</div>
						<p class="text-muted-foreground mt-0.5 text-xs">
							Travel mode: {listing.data.network_mode}
						</p>
					</div>
					<label class="flex shrink-0 items-center gap-2 text-sm">
						<span class="text-muted-foreground">Compare legacy (parity)</span>
						<Switch checked={compareLegacy} onCheckedChange={(v) => (compareLegacy = v)} />
					</label>
				</div>
				<div class="bg-muted mt-3 h-2 w-full overflow-hidden rounded-full">
					<div
						class="h-full rounded-full bg-emerald-500 transition-all"
						style="width: {overallPct}%"
					></div>
				</div>
			</div>

			<!-- Family sections -->
			<div class="flex flex-col gap-4">
				{#each groups as g (g.key)}
					<IndicatorFamilySection
						group={g}
						collapsed={collapsed.has(g.key)}
						{running}
						{compareLegacy}
						{live}
						onToggle={() => toggle(g.key)}
					/>
				{/each}
			</div>
		{/if}
	{/if}
</div>
