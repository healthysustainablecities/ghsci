<script lang="ts">
	// Indicators: the project's indicator catalog with computed status, and the
	// explicit "Compute indicators" action. Deliberately separate from Explore:
	// the map auto-builds INGESTED data (loaders only); indicator computation is
	// a heavier, user-triggered `indicator_only` run launched from this page.
	import { browser } from '$app/environment';
	import { goto } from '$app/navigation';
	import { Calculator } from '@lucide/svelte';
	import { useQueryClient } from '@tanstack/svelte-query';
	import { problemMessage } from '$lib/api/submit';
	import { projectStore } from '$lib/stores/project.svelte';
	import { Button } from '$lib/components/ui/button';
	import { projectIndicatorsQuery, triggerIndicatorRun } from '$lib/api/indicators';
	import { runProgressQuery, runFailuresQuery, RUN_TERMINAL } from '$lib/api/layers';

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

	const items = $derived(listing.data?.items ?? []);
	const computedCount = $derived(items.filter((i) => i.computed).length);

	function fmtWhen(iso: string | null | undefined): string {
		if (!iso) return '';
		return new Date(iso).toLocaleString();
	}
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
			<p class="text-muted-foreground text-sm">
				<span class="text-foreground font-semibold tabular-nums">{computedCount}</span>
				of <span class="tabular-nums">{items.length}</span> indicators computed
				<span class="text-muted-foreground/70">(travel mode: {listing.data.network_mode})</span>
			</p>
		{/if}

		<div class="overflow-hidden rounded-lg border">
			<table class="w-full text-sm">
				<thead class="bg-muted/50 text-muted-foreground text-left text-xs uppercase">
					<tr>
						<th class="px-4 py-2 font-medium">Indicator</th>
						<th class="px-4 py-2 font-medium">Grain</th>
						<th class="px-4 py-2 font-medium">Unit</th>
						<th class="px-4 py-2 font-medium">Status</th>
						<th class="px-4 py-2 font-medium">Computed at</th>
					</tr>
				</thead>
				<tbody class="divide-y">
					{#each items as item (item.slug)}
						<tr class="hover:bg-muted/30">
							<td class="px-4 py-2">
								<div class="font-medium">{item.name}</div>
								<div class="text-muted-foreground font-mono text-xs">{item.slug}</div>
							</td>
							<td class="text-muted-foreground px-4 py-2">{item.result_grain}</td>
							<td class="text-muted-foreground px-4 py-2">{item.unit ?? '—'}</td>
							<td class="px-4 py-2">
								{#if item.computed}
									<span
										class="inline-flex items-center rounded-full border border-emerald-500/20 bg-emerald-500/10 px-2 py-0.5 text-xs font-semibold text-emerald-500"
									>
										Computed
									</span>
								{:else}
									<span
										class="text-muted-foreground bg-muted inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium"
									>
										Not computed
									</span>
								{/if}
							</td>
							<td class="text-muted-foreground px-4 py-2 text-xs tabular-nums">
								{fmtWhen(item.completed_at)}
							</td>
						</tr>
					{/each}
				</tbody>
			</table>
		</div>
	{/if}
</div>
