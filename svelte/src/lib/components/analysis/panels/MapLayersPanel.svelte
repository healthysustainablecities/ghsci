<script lang="ts">
	// Panel: choose which input layers are drawn under the indicator surface.
	//
	// Thin by design — LayerPanel already owns the role grouping and per-layer
	// colour override. This exists so the rail's
	// registry has a uniform `{ workspace }` component to mount, not to add chrome.
	import LayerPanel from '#lib/components/layers/LayerPanel.svelte';
	import type { AnalysisWorkspace } from '#lib/analysis/workspace.js';

	let { workspace }: { workspace: AnalysisWorkspace } = $props();
</script>

<LayerPanel layers={workspace.layers} surfaceAbove={workspace.surfaceAbove} />
