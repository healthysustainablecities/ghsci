<script lang="ts">
	// Floating layer toggle panel. Each row binds its layer's `visible` flag (the
	// parent owns the $state array, so toggling here drives the map directly).
	import type { LayerManifestEntry } from '$lib/api/layers';

	type VisibleLayer = LayerManifestEntry & { visible: boolean };

	let { layers }: { layers: VisibleLayer[] } = $props();
</script>

<div
	class="bg-card/95 text-card-foreground absolute top-4 right-4 z-10 w-64 space-y-3 rounded-xl border p-4 shadow-lg backdrop-blur"
>
	<h2 class="text-muted-foreground text-xs font-semibold tracking-wide uppercase">Layers</h2>
	<ul class="space-y-2">
		{#each layers as layer (layer.type_slug)}
			<li>
				<label class="flex cursor-pointer items-center gap-2 text-sm">
					<input type="checkbox" bind:checked={layer.visible} class="accent-current" />
					<span
						class="inline-block h-3 w-3 shrink-0 rounded-sm border"
						style="background-color: {layer.color}"
					></span>
					<span class="flex-1 truncate">{layer.name}</span>
					<span class="text-muted-foreground font-mono text-xs">
						{layer.count.toLocaleString()}
					</span>
				</label>
			</li>
		{/each}
	</ul>
</div>
