<script lang="ts">
	// Explore: a project-scoped map of the pipeline's produced layers. Slice 1
	// renders the GeoJSON layers (region, grid cells); MVT + raster layers land in
	// later slices but already flow through the same manifest.
	import { goto } from '$app/navigation';
	import { projectStore } from '$lib/stores/project.svelte';
	import ApplyControl from '$lib/components/apply/ApplyControl.svelte';
	import { layersManifestQuery, regionBboxQuery, type LayerManifestEntry } from '$lib/api/layers';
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

	// Working layer list = manifest + a `visible` flag the panel toggles. Seeded
	// once PER PROJECT from the manifest: a plain refetch never clobbers the
	// user's toggles, but switching projects re-seeds (else the panel would show
	// the previous project's layers).
	let layers = $state<VisibleLayer[]>([]);
	let initializedFor: string | null = null;
	// Seed only from a manifest that actually HAS data — during an apply the
	// manifest is empty (pipeline_running), so seeding then would latch
	// `initializedFor` to [] and never pick up the real layers once the apply
	// finishes.
	$effect(() => {
		const data = manifest.data;
		if (!data || !data.has_data || initializedFor === projectStore.id) return;
		layers = data.layers.map((entry) => ({ ...entry, visible: entry.default_visible }));
		initializedFor = projectStore.id;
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
		<span class="text-muted-foreground text-xs">Pipeline layers</span>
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
		{:else if manifest.data?.pipeline_running}
			<div class="flex h-full flex-col items-center justify-center gap-4 px-6 text-center">
				<span
					class="text-muted-foreground h-6 w-6 animate-spin rounded-full border-2 border-current border-t-transparent"
				></span>
				<p class="text-muted-foreground max-w-md text-sm">
					Pipeline running — building map data… This view updates automatically when it finishes.
				</p>
			</div>
		{:else if !manifest.data?.has_data}
			<div class="flex h-full flex-col items-center justify-center gap-4 px-6 text-center">
				<p class="text-muted-foreground max-w-md text-sm">
					No pipeline layers yet — apply this project's configuration to generate them.
				</p>
				<ApplyControl projectId={projectStore.id} config={projectStore.config} />
				<a href="/settings/general" class="text-muted-foreground text-xs underline">
					Edit configuration in Settings
				</a>
			</div>
		{:else}
			<LayerMap
				projectId={projectStore.id}
				{layers}
				bbox={region.data ?? null}
				version={manifest.data?.version ?? null}
			/>
			<LayerPanel {layers} />
		{/if}
	</div>
</div>
