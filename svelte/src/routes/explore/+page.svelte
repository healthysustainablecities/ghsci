<script lang="ts">
	// Explore: a project-scoped map of the pipeline's produced layers, and the
	// single place the pipeline runs. Opening this page builds on demand — when
	// the data is missing (`empty`) or the config changed since it was built
	// (`stale`), it auto-applies; when it's `fresh` it just shows the map. The
	// freshness verdict (`data_state`) is computed server-side; this view only
	// renders it and fires the build. No manual "Apply" button.
	import { browser } from '$app/environment';
	import { goto } from '$app/navigation';
	import { RotateCw, SlidersHorizontal } from '@lucide/svelte';
	import { useQueryClient } from '@tanstack/svelte-query';
	import { api } from '$lib/api/client';
	import { problemMessage } from '$lib/api/submit';
	import { projectStore } from '$lib/stores/project.svelte';
	import { Button } from '$lib/components/ui/button';
	import {
		layersManifestQuery,
		regionBboxQuery,
		runProgressQuery,
		RUN_TERMINAL,
		type LayerManifestEntry
	} from '$lib/api/layers';
	import LayerMap from '$lib/components/explore/LayerMap.svelte';
	import LayerPanel from '$lib/components/explore/LayerPanel.svelte';

	type VisibleLayer = LayerManifestEntry & { visible: boolean };

	// Project-scoped: with no project open, bounce to the selector.
	$effect(() => {
		if (!projectStore.id) goto('/');
	});

	const projectId = () => projectStore.id;
	const manifest = layersManifestQuery(projectId);
	const region = regionBboxQuery(projectId);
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
		runId ?? (dataState === 'building' ? (m?.last_run?.run_id ?? null) : null)
	);
	const progress = runProgressQuery(() => activeRunId);
	const progressStatus = $derived(
		(progress.data as { status?: string } | undefined)?.status ?? null
	);
	const progressTerminal = $derived(!!progressStatus && RUN_TERMINAL.has(progressStatus));
	const counts = $derived(
		(progress.data as { task_counts?: Record<string, number> } | undefined)?.task_counts ?? null
	);
	const currentStep = $derived(
		(progress.data as { currentStep?: string | null } | undefined)?.currentStep ?? null
	);
	const doneCount = $derived(
		counts ? counts.succeeded + counts.failed + counts.skipped + counts.cancelled : 0
	);

	// Actively building: posting the apply, our run is non-terminal, or the server
	// says empty/stale/building (an auto-build is imminent or running). Suppressed
	// once the last trigger surfaced an error, so those states show instead.
	const building = $derived(
		!incompleteMsg &&
			!applyError &&
			(posting ||
				(!!runId && !progressTerminal) ||
				['building', 'empty', 'stale'].includes(dataState ?? ''))
	);

	async function triggerApply() {
		// Reset error + terminal-notified guard so a rebuild re-invalidates.
		applyError = null;
		incompleteMsg = null;
		notified = null;
		runId = null;
		posting = true;
		try {
			const { data, error, response } = await api.POST('/api/v1/projects/{project_id}/apply', {
				params: { path: { project_id: projectStore.id } },
				body: projectStore.config as never
			});
			if (error || !data) {
				if (response?.status === 400) incompleteMsg = problemMessage(error);
				else applyError = problemMessage(error);
				return;
			}
			runId = (data as { run_id: string }).run_id;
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
			(dataState === 'empty' || dataState === 'stale') &&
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
			qc.invalidateQueries({ queryKey: ['layers', projectStore.id] });
			qc.invalidateQueries({ queryKey: ['region-bbox', projectStore.id] });
		}
	});

	// Working layer list = manifest + a `visible` flag the panel toggles. Re-seeded
	// per (project, version): a plain refetch keeps the user's toggles, but a switch
	// or a rebuild (new version) re-seeds so the panel matches the live data.
	let layers = $state<VisibleLayer[]>([]);
	let seededKey: string | null = null;
	$effect(() => {
		if (!m || !m.has_data) return;
		const key = `${projectStore.id}:${m.version}`;
		if (seededKey === key) return;
		layers = m.layers.map((entry) => ({ ...entry, visible: entry.default_visible }));
		seededKey = key;
	});
</script>

<svelte:head><title>GHSCI — Explore</title></svelte:head>

<div class="flex h-screen flex-col">
	<header class="flex items-center justify-between border-b px-6 py-3">
		<div class="flex items-center gap-4">
			<a href="/" class="text-muted-foreground hover:text-foreground text-sm">&larr; Dashboard</a>
			<h1 class="text-lg font-bold tracking-tight">
				{projectStore.config.name || 'Explore'}
			</h1>
		</div>
		<div class="flex items-center gap-3">
			{#if m?.has_data && !building}
				<Button
					variant="outline"
					size="sm"
					class="gap-1.5"
					onclick={triggerApply}
					title="Re-run the pipeline with the current configuration"
				>
					<RotateCw class="size-3.5" /> Rebuild
				</Button>
			{/if}
			<a
				href="/preferences"
				class="text-muted-foreground hover:text-foreground inline-flex items-center gap-1.5 text-xs"
			>
				<SlidersHorizontal class="size-3.5" /> Preferences
			</a>
		</div>
	</header>

	<div class="relative flex-1">
		{#if !projectStore.id}
			<!-- redirecting to the selector -->
		{:else if manifest.isPending}
			<div class="text-muted-foreground flex h-full items-center justify-center text-sm">
				Loading layers…
			</div>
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
			<div class="flex h-full flex-col items-center justify-center gap-4 px-6 text-center">
				<span
					class="text-muted-foreground h-6 w-6 animate-spin rounded-full border-2 border-current border-t-transparent"
				></span>
				<p class="text-muted-foreground max-w-md text-sm">
					Building map data{#if currentStep}&nbsp;— {currentStep}{/if}…
					{#if counts && counts.total > 0}<span class="tabular-nums"
							>· {doneCount}/{counts.total}</span
						>{/if}
				</p>
				<p class="text-muted-foreground/70 max-w-md text-xs">
					This updates automatically when it finishes.
				</p>
			</div>
		{:else if applyError || dataState === 'failed'}
			<div class="flex h-full flex-col items-center justify-center gap-3 px-6 text-center">
				<p class="text-destructive max-w-md text-sm font-medium">Build failed</p>
				<p class="text-muted-foreground max-w-md text-xs">
					{applyError ?? m?.last_run?.error ?? 'The last build did not complete.'}
				</p>
				<div class="flex items-center gap-3">
					<Button size="sm" onclick={triggerApply} class="gap-1.5">
						<RotateCw class="size-3.5" /> Retry
					</Button>
					<a href="/settings/general" class="text-muted-foreground text-xs underline">
						Edit configuration
					</a>
				</div>
			</div>
		{:else if m?.has_data}
			<LayerMap
				projectId={projectStore.id}
				{layers}
				bbox={region.data ?? null}
				version={m?.version ?? null}
			/>
			<LayerPanel {layers} />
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
</div>
