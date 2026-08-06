<script lang="ts">
	// A layer's legend glyph, drawn as the geometry it actually paints.
	//
	// Not a generic colour square. Next to a checkbox, a second same-sized square
	// reads as a second checkbox — you cannot tell which one toggles and which one
	// edits. Shaped like the thing it represents, it stops being a control at a
	// glance and starts being a legend: a bar for lines, a dot for points, a filled
	// rect for polygons, a ramp for a choropleth.
	//
	// Presentational only. Editing lives behind the row's own affordance, so this
	// never needs to be interactive.
	import PaletteSwatches from './PaletteSwatches.svelte';
	import type { RenderKind } from './paint';

	let {
		renderAs,
		color,
		opacity = 1,
		size = 1,
		ramp = null
	}: {
		renderAs: RenderKind;
		color: string;
		opacity?: number;
		/** The layer's px size — the glyph tracks it so a 4px line looks like one. */
		size?: number;
		/** Choropleth colours. When present they replace the flat glyph entirely:
		 *  a graduated layer has no single colour to show. */
		ramp?: readonly string[] | null;
	} = $props();

	// Legible at both ends: a 0.25px hairline still has to be visible here, and a
	// 8px line must not blow the row's height.
	const strokeHeight = $derived(Math.max(2, Math.min(6, size)));
	const dotSize = $derived(Math.max(5, Math.min(12, size * 1.5)));
</script>

<span class="flex size-4 shrink-0 items-center justify-center" aria-hidden="true">
	{#if ramp}
		<span
			class="border-border/60 grid h-3 w-4 overflow-hidden rounded-[3px] border"
			style={`grid-template-columns: repeat(${ramp.length}, minmax(0, 1fr));`}
		>
			<PaletteSwatches colors={ramp} keyPrefix="symbol-" />
		</span>
	{:else if renderAs === 'line'}
		<span
			class="w-4 rounded-full"
			style={`height:${strokeHeight}px;background:${color};opacity:${opacity}`}
		></span>
	{:else if renderAs === 'circle'}
		<span
			class="rounded-full"
			style={`width:${dotSize}px;height:${dotSize}px;background:${color};opacity:${opacity}`}
		></span>
	{:else}
		<!-- Fill: the catalog's colour is the BORDER colour for polygons, so the glyph
			 shows a tinted body inside a solid edge, the way the map draws it. -->
		<span
			class="h-3.5 w-4 rounded-[3px] border"
			style={`border-color:${color};background:${color};background-clip:padding-box;opacity:${opacity}`}
		></span>
	{/if}
</span>
