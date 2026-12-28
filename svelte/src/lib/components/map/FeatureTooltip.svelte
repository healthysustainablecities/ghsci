<script lang="ts">
	// Presentational hover-tooltip card: renders a title + label/value rows from a
	// TooltipDescriptor and a feature's properties, skipping empty values. Generic —
	// it knows nothing about which map or layer the feature came from. Reusable in
	// any Popup/overlay; the per-layer descriptors live in the catalog.
	import { X } from '@lucide/svelte';

	import * as m from '#lib/paraglide/messages.js';
	import { tooltipRows, tooltipTitle, type FeatureProps, type TooltipDescriptor } from './tooltip';

	let {
		descriptor,
		properties,
		updating = false,
		onclose
	}: {
		descriptor: TooltipDescriptor;
		properties: FeatureProps;
		/** The values are old ones, kept until the new ones are read. */
		updating?: boolean;
		/** A pinned card closes: given, the card shows a close button. */
		onclose?: () => void;
	} = $props();

	const title = $derived(tooltipTitle(descriptor, properties));
	const rows = $derived(tooltipRows(descriptor, properties));
</script>

<!-- Self-contained themed card: MapLibre's popup chrome (white box, padding, tip)
	 is neutralized by BaseMap, so the tooltip carries its own background — readable
	 regardless of the popup's default styling and the app theme. -->
<div
	class="bg-popover text-popover-foreground border-border max-w-[16rem] min-w-[8rem] space-y-1 rounded-lg border px-2.5 py-2 text-xs shadow-md"
	data-testid="feature-tooltip"
>
	{#if title || onclose}
		<div class="flex items-start gap-2">
			<p class="flex-1 leading-tight font-semibold">{title}</p>
			{#if onclose}
				<button
					type="button"
					class="text-muted-foreground hover:text-foreground focus-visible:ring-ring touch-area pointer-coarse:after:-inset-4 -mt-0.5 -mr-1 rounded-sm outline-hidden focus-visible:ring-2"
					aria-label={m.card_close()}
					onclick={onclose}
				>
					<X class="h-3.5 w-3.5" />
				</button>
			{/if}
		</div>
	{/if}
	{#if rows.length}
		<dl class="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5">
			{#each rows as row (row.label)}
				<dt class="text-muted-foreground">{row.label}</dt>
				<dd class="text-right font-medium break-words">{row.value}</dd>
			{/each}
		</dl>
	{/if}
	{#if updating}
		<p class="text-muted-foreground">{m.map_card_updating()}</p>
	{/if}
</div>
