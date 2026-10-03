<script lang="ts">
	// A graduated colour legend driven by an EXPLICIT scale + label — the generic
	// core extracted from ChoroplethLegend so any caller (the Explore manifest layer,
	// or the Results explorer's client-computed scale) can render the same swatches.
	// It renders the SAME `ChoroplethScale` the map paints, so the legend always
	// matches the drawn colours.
	import type { ChoroplethScale } from '#lib/choropleth/index.js';
	import { compact } from '#lib/utils.js';
	import PaletteSwatches from './PaletteSwatches.svelte';

	// `note` is the honesty line under the swatches — how the scale was chosen, and
	// whether it actually separates this data (see `scaleNote`). Absent when the map
	// speaks for itself; the caller composes it, this just renders it.
	let {
		scale,
		label = '',
		note = null
	}: { scale: ChoroplethScale; label?: string; note?: string | null } = $props();
</script>

<div class="space-y-1">
	{#if label}
		<div class="text-muted-foreground text-[11px] font-medium">{label}</div>
	{/if}
	<!-- Class colours, in order — identical to the map's `step` ramp. -->
	<div class="flex h-2 overflow-hidden rounded-sm border">
		<PaletteSwatches colors={scale.colors} layout="flex" />
	</div>
	<div class="text-muted-foreground flex justify-between text-[10px] tabular-nums">
		<span>{compact(scale.min)}</span>
		<span>{compact(scale.max)}</span>
	</div>
	{#if note}
		<div class="text-muted-foreground/80 text-[10px] leading-snug text-balance">{note}</div>
	{/if}
</div>
