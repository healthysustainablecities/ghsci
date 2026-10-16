<script lang="ts">
	// Presentational hover-tooltip card: renders a title + label/value rows from a
	// TooltipDescriptor and a feature's properties, skipping empty values. Generic —
	// it knows nothing about which map or layer the feature came from. Reusable in
	// any Popup/overlay; the per-layer descriptors live in the catalog.
	import * as m from '#lib/paraglide/messages.js';
	import { tooltipRows, tooltipTitle, type FeatureProps, type TooltipDescriptor } from './tooltip';

	let {
		descriptor,
		properties,
		fallbackTitle = '',
		aggregate = false
	}: {
		descriptor: TooltipDescriptor;
		properties: FeatureProps;
		/** Heading used when the descriptor has no `title` (typically the layer name). */
		fallbackTitle?: string;
		/** The feature is an overview block, so its values are averages: say so. */
		aggregate?: boolean;
	} = $props();

	const title = $derived(tooltipTitle(descriptor, properties, fallbackTitle));
	const rows = $derived(tooltipRows(descriptor, properties));
</script>

<!-- Self-contained themed card: MapLibre's popup chrome (white box, padding, tip)
	 is neutralized by BaseMap, so the tooltip carries its own background — readable
	 regardless of the popup's default styling and the app theme. -->
<div
	class="bg-popover text-popover-foreground border-border max-w-[16rem] min-w-[8rem] space-y-1 rounded-lg border px-2.5 py-2 text-xs shadow-md"
	data-testid="feature-tooltip"
>
	{#if title}
		<p class="leading-tight font-semibold">{title}</p>
	{/if}
	{#if aggregate}
		<p class="text-muted-foreground leading-tight">{m.map_tooltip_area_average()}</p>
	{/if}
	{#if rows.length}
		<dl class="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5">
			{#each rows as row (row.label)}
				<dt class="text-muted-foreground">{row.label}</dt>
				<dd class="text-right font-medium break-words">{row.value}</dd>
			{/each}
		</dl>
	{/if}
</div>
