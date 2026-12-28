<script lang="ts">
	import { Progress as ProgressPrimitive, type WithoutChildrenOrChild } from 'bits-ui';
	import { cn } from '#lib/utils.js';

	let {
		class: className,
		max = 100,
		value,
		...restProps
	}: WithoutChildrenOrChild<ProgressPrimitive.RootProps> = $props();

	// `value == null` (null/undefined) → indeterminate: an animated chip slides across
	// the track. A number → determinate width via translateX. bits-ui sets the
	// `progressbar` role + aria values for both states.
</script>

<ProgressPrimitive.Root
	data-slot="progress"
	class={cn(
		'bg-muted relative flex h-1 w-full items-center overflow-x-hidden rounded-full',
		className
	)}
	value={value ?? null}
	{max}
	{...restProps}
>
	{#if value == null}
		<div
			data-slot="progress-indicator"
			class="bg-primary animate-progress-indeterminate absolute inset-y-0 w-2/5 rounded-full"
		></div>
	{:else}
		<div
			data-slot="progress-indicator"
			class="bg-primary size-full flex-1 transition-all"
			style="transform: translateX(-{100 - (100 * value) / (max ?? 1)}%)"
		></div>
	{/if}
</ProgressPrimitive.Root>
