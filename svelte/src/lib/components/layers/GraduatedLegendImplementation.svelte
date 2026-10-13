<script lang="ts">
	// A graduated colour legend driven by an EXPLICIT scale + label, so any caller
	// (today the Analysis page's results map) renders the same swatches.
	// It renders the SAME `ChoroplethScale` the map paints, so the legend always
	// matches the drawn colours.
	//
	// It is also where the painted layer is explained and switched off, as in Felt
	// and ArcGIS Online: ⓘ opens what the indicator measures on demand, and the eye
	// hides the surface while the legend stays, so it can be shown again.
	import { Eye, EyeOff } from '@lucide/svelte';
	import type { ChoroplethScale } from '#lib/choropleth/index.js';
	import IndicatorAbout from '#lib/components/indicators/IndicatorAbout.svelte';
	import * as m from '#lib/paraglide/messages.js';
	import { compact } from '#lib/utils.js';
	import PaletteSwatches from './PaletteSwatches.svelte';

	let {
		scale,
		label = '',
		about = null,
		visible = true,
		onToggleVisible
	}: {
		scale: ChoroplethScale;
		label?: string;
		/** What the layer measures, its unit and grain, and how it was formed. */
		about?: { summary: string; detail: string; basis: string } | null;
		visible?: boolean;
		onToggleVisible?: () => void;
	} = $props();

	const iconButton =
		'text-muted-foreground hover:text-accent-foreground hover:bg-accent focus-visible:ring-ring flex size-6 shrink-0 items-center justify-center rounded-md outline-none focus-visible:ring-2';
</script>

<div class="space-y-1">
	{#if label || about || onToggleVisible}
		<div class="flex items-start gap-0.5">
			<div class="text-muted-foreground min-w-0 flex-1 pt-1 text-[11px] font-medium">{label}</div>
			{#if about}
				<IndicatorAbout {label} {about} />
			{/if}
			{#if onToggleVisible}
				<button
					type="button"
					aria-pressed={!visible}
					aria-label={visible ? m.legend_hide() : m.legend_show()}
					title={visible ? m.legend_hide() : m.legend_show()}
					data-testid="indicator-visibility"
					onclick={onToggleVisible}
					class={iconButton}
				>
					{#if visible}<Eye class="size-3.5" />{:else}<EyeOff class="size-3.5" />{/if}
				</button>
			{/if}
		</div>
	{/if}
	<!-- Class colours, in order — identical to the map's `step` ramp. Faded while
		 the layer is hidden, when they key nothing on screen. -->
	<div class={['space-y-1 transition-opacity', !visible && 'opacity-40']}>
		<div class="flex h-2 overflow-hidden rounded-sm border">
			<PaletteSwatches colors={scale.colors} layout="flex" />
		</div>
		<div class="text-muted-foreground flex justify-between text-[10px] tabular-nums">
			<span>{compact(scale.min)}</span>
			<span>{compact(scale.max)}</span>
		</div>
	</div>
</div>
