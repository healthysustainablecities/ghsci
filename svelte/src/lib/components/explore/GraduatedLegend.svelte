<script lang="ts">
	// A graduated colour legend driven by an EXPLICIT scale + label — the generic
	// core extracted from ChoroplethLegend so any caller (the Explore manifest layer,
	// or the Results explorer's client-computed scale) can render the same swatches.
	// It renders the SAME `ChoroplethScale` the map paints, so the legend always
	// matches the drawn colours.
	import type { ChoroplethScale } from '$lib/choropleth';
	import { compact } from '$lib/utils';

	let { scale, label = '' }: { scale: ChoroplethScale; label?: string } = $props();
</script>

<div class="space-y-1">
	{#if label}
		<div class="text-muted-foreground text-[11px] font-medium">{label}</div>
	{/if}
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
