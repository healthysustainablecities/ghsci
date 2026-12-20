<script lang="ts">
	// shadcn-style single-value slider over bits-ui (mirrors the ui/button wrapper
	// pattern). We only ever need single-value sliders, so the API is focused on
	// that — `bind:value` is a plain number.
	import { Slider as SliderPrimitive } from 'bits-ui';
	import { cn } from '#lib/utils.js';

	let {
		value = $bindable(0),
		min = 0,
		max = 100,
		step = 1,
		disabled = false,
		onValueChange,
		onValueCommit,
		ariaLabel,
		thumbPositioning = 'contain',
		class: className
	}: {
		value?: number;
		min?: number;
		max?: number;
		step?: number;
		disabled?: boolean;
		/** Fires while dragging. Use with a one-way `value` for controlled sliders
		 *  (e.g. a value derived from a store with sparse defaults). */
		onValueChange?: (value: number) => void;
		/** Fires once, on release. The one to use when each change costs something
		 *  — a request, a recompute — since `onValueChange` fires per pixel. */
		onValueCommit?: (value: number) => void;
		/** Names the THUMB, which is the element carrying `role="slider"`. A
		 *  `<Label for>` pointing at a neighbouring number input does not reach it,
		 *  and an unnamed slider is a serious axe violation. */
		ariaLabel?: string;
		/** `contain` keeps the thumb inside the track; `exact` centres it on its
		 *  value, as anything drawn along the track at a value (tick marks) is. */
		thumbPositioning?: 'contain' | 'exact';
		class?: string;
	} = $props();
</script>

<SliderPrimitive.Root
	bind:value
	type="single"
	{min}
	{max}
	{step}
	{disabled}
	{onValueChange}
	{onValueCommit}
	{thumbPositioning}
	data-slot="slider"
	class={cn('relative flex w-full touch-none items-center select-none', className)}
>
	{#snippet children({ thumbItems })}
		<span class="bg-muted relative h-1.5 w-full grow overflow-hidden rounded-full">
			<SliderPrimitive.Range class="bg-primary absolute h-full" />
		</span>
		{#each thumbItems as thumb (thumb.index)}
			<SliderPrimitive.Thumb
				index={thumb.index}
				aria-label={ariaLabel}
				class="border-primary bg-background ring-ring block size-4 shrink-0 rounded-full border shadow transition-[color,box-shadow] focus-visible:ring-2 focus-visible:outline-hidden disabled:pointer-events-none disabled:opacity-50"
			/>
		{/each}
	{/snippet}
</SliderPrimitive.Root>
