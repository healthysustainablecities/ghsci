<script lang="ts">
	// Graduated legend for a choropleth layer (e.g. grid cells by population). It
	// renders the SAME scale the map paints — `choroplethScaleFromMeta` over the
	// manifest's server-computed `choropleth` metadata — so the swatches always
	// match the drawn colours, with no extra data fetch.
	import type { LayerManifestEntry } from '$lib/api/layers';
	import { choroplethScaleFromMeta } from './paint';
	import { attrLabel } from './layerCatalog';

	let { layer }: { layer: LayerManifestEntry } = $props();

	const scale = $derived(layer.choropleth ? choroplethScaleFromMeta(layer.choropleth) : null);

	// Compact number for the legend bounds (1.2k / 3.4M / 850).
	function compact(n: number): string {
		const abs = Math.abs(n);
		if (abs >= 1e6) return (n / 1e6).toFixed(1).replace(/\.0$/, '') + 'M';
		if (abs >= 1e3) return (n / 1e3).toFixed(1).replace(/\.0$/, '') + 'k';
		return Math.round(n).toLocaleString();
	}

	// Human label for the attribute key (population_total → Population). Shared with
	// the hover tooltip via the catalog's `attrLabel` (single source).
	const label = $derived(layer.choropleth ? attrLabel(layer.choropleth.attribute) : '');
</script>

{#if scale}
	<div class="space-y-1 pl-6">
		<div class="text-muted-foreground text-[11px] font-medium">{label}</div>
		<!-- Class colours, in order — identical to the map's `step` ramp. -->
		<div class="flex h-2 overflow-hidden rounded-sm border">
			{#each scale.colors as c, i (i)}
				<span class="flex-1" style={`background-color:${c}`}></span>
			{/each}
		</div>
		<div class="text-muted-foreground flex justify-between text-[10px] tabular-nums">
			<span>{compact(scale.min)}</span>
			<span>{compact(scale.max)}</span>
		</div>
	</div>
{/if}
