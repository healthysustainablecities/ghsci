<script lang="ts">
	// Panel: choose which input layers are drawn under the indicator surface.
	//
	// Thin by design — LayerPanel already owns the role grouping, the per-layer
	// colour override and the buffer-extent note. This exists so the rail's
	// registry has a uniform `{ workspace }` component to mount, not to add chrome.
	import LayerPanel from '$lib/components/explore/LayerPanel.svelte';
	import type { AnalysisWorkspace } from '$lib/state/analysisWorkspace';

	let { workspace }: { workspace: AnalysisWorkspace } = $props();
</script>

{#if workspace.layers.length}
	<LayerPanel layers={workspace.layers} />
{:else}
	<p class="text-muted-foreground px-1 py-2 text-xs">
		No layers yet — run the analysis to build them.
	</p>
{/if}
