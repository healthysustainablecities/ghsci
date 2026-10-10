<script lang="ts">
	// A graduated colour legend driven by an EXPLICIT scale + label, so any caller
	// (today the Analysis page's results map) renders the same swatches.
	// It renders the SAME `ChoroplethScale` the map paints, so the legend always
	// matches the drawn colours.
	//
	// It is also where the painted layer is explained and switched off, as in Felt
	// and ArcGIS Online: ⓘ opens what the indicator measures on demand, and the eye
	// hides the surface while the legend stays, so it can be shown again.
	import { Eye, EyeOff, Info } from '@lucide/svelte';
	import type { ChoroplethScale } from '#lib/choropleth/index.js';
	import * as Popover from '#lib/components/ui/popover/index.js';
	import { compact } from '#lib/utils.js';
	import PaletteSwatches from './PaletteSwatches.svelte';

	// `note` is the honesty line under the swatches — how the scale was chosen, and
	// whether it actually separates this data (see `scaleNote`). Absent when the map
	// speaks for itself; the caller composes it, this just renders it.
	let {
		scale,
		label = '',
		note = null,
		about = null,
		visible = true,
		onToggleVisible
	}: {
		scale: ChoroplethScale;
		label?: string;
		note?: string | null;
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
				<Popover.Root>
					<Popover.Trigger
						aria-label={`About ${label}`}
						title={`About ${label}`}
						data-testid="indicator-about"
						class={iconButton}
					>
						<Info class="size-3.5" />
					</Popover.Trigger>
					<Popover.Content side="top" align="start" sideOffset={6} class="w-72 space-y-1.5 p-3">
						<p class="text-sm font-medium">{label}</p>
						<p class="text-muted-foreground text-xs">{about.summary}</p>
						<p class="text-muted-foreground text-[11px]">{about.detail}</p>
						{#if about.basis}
							<p class="text-muted-foreground text-[11px]">{about.basis}</p>
						{/if}
					</Popover.Content>
				</Popover.Root>
			{/if}
			{#if onToggleVisible}
				<button
					type="button"
					aria-pressed={!visible}
					aria-label={visible ? 'Hide indicator layer' : 'Show indicator layer'}
					title={visible ? 'Hide indicator layer' : 'Show indicator layer'}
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
	{#if note}
		<div class="text-muted-foreground/80 text-[10px] leading-snug text-balance">{note}</div>
	{/if}
</div>
