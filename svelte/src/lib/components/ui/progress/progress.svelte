<script lang="ts">
	import { Progress as ProgressPrimitive } from 'bits-ui';
	import { cn, type WithoutChildrenOrChild } from '#lib/utils.js';

	let {
		ref = $bindable(null),
		class: className,
		max = 100,
		value,
		...restProps
	}: WithoutChildrenOrChild<ProgressPrimitive.RootProps> = $props();

	// `value == null` (null/undefined) → indeterminate: an animated chip slides across
	// the track. A number → determinate width via translateX. bits-ui sets the
	// `progressbar` role + aria values for both states.
	const indeterminate = $derived(value == null);
</script>

<ProgressPrimitive.Root
	bind:ref
	data-slot="progress"
	class={cn(
		'bg-muted relative flex h-1 w-full items-center overflow-x-hidden rounded-full',
		className
	)}
	value={indeterminate ? null : value}
	{max}
	{...restProps}
>
	{#if indeterminate}
		<div
			data-slot="progress-indicator"
			class="bg-primary animate-progress-indeterminate absolute inset-y-0 w-2/5 rounded-full"
		></div>
	{:else}
		<div
			data-slot="progress-indicator"
			class="bg-primary size-full flex-1 transition-all"
			style="transform: translateX(-{100 - (100 * (value ?? 0)) / (max ?? 1)}%)"
		></div>
	{/if}
</ProgressPrimitive.Root>
