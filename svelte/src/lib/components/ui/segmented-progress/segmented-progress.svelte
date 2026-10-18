<script lang="ts" module>
	export type ProgressSegment = {
		/** Relative width. */
		weight: number;
		/** 0–1. */
		fill: number;
		tone?: 'busy' | 'ok' | 'attention' | 'muted' | 'destructive';
		/** `live` sweeps a sheen over the fill, `parked` moves stripes on it, and
		 *  `sweep` replaces the fill with the indeterminate chip. */
		motion?: 'live' | 'parked' | 'sweep';
	};
</script>

<script lang="ts">
	// One progress bar made of weighted segments: ONE `progressbar` for one fact
	// (three Progress components would announce three). The segments are drawing
	// only; `value` and `valueText` are what assistive technology reads.
	import { Progress as ProgressPrimitive } from 'bits-ui';
	import { cn } from '#lib/utils.js';

	let {
		segments,
		value = null,
		valueText,
		label,
		class: className
	}: {
		segments: ReadonlyArray<ProgressSegment>;
		/** 0–100, or null when there is no figure to give (indeterminate). */
		value?: number | null;
		valueText?: string;
		label: string;
		class?: string;
	} = $props();

	const TONE = {
		busy: 'bg-busy',
		ok: 'bg-ok',
		attention: 'bg-attention',
		muted: 'bg-muted-foreground/50',
		destructive: 'bg-destructive'
	} as const;
</script>

<ProgressPrimitive.Root
	data-slot="segmented-progress"
	{value}
	max={100}
	aria-label={label}
	aria-valuetext={valueText}
	class={cn('flex w-full gap-1', className)}
>
	{#each segments as segment, index (index)}
		{@const tone = TONE[segment.tone ?? 'busy']}
		<div
			class="bg-foreground/10 relative h-1.5 min-w-0 basis-0 overflow-hidden rounded-full"
			style:flex-grow={segment.weight}
		>
			{#if segment.motion === 'sweep'}
				<div
					class={cn('animate-progress-indeterminate absolute inset-y-0 w-2/5 rounded-full', tone)}
				></div>
			{:else}
				<div
					class={cn(
						'h-full rounded-full transition-[width] duration-300',
						tone,
						segment.motion === 'live' && 'animate-progress-sheen',
						segment.motion === 'parked' && 'animate-progress-stripes'
					)}
					style:width="{Math.min(Math.max(segment.fill, 0), 1) * 100}%"
				></div>
			{/if}
		</div>
	{/each}
</ProgressPrimitive.Root>
