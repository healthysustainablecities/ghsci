<script lang="ts" module>
	import { type VariantProps, tv } from 'tailwind-variants';

	// Bar color. `default` is the neutral primary fill; `success` (emerald) matches the
	// indicators "computed" progress used by the catalog + family cards.
	export const progressVariants = tv({
		variants: {
			variant: {
				default: 'bg-primary',
				success: 'bg-emerald-500'
			}
		},
		defaultVariants: {
			variant: 'default'
		}
	});

	export type ProgressVariant = VariantProps<typeof progressVariants>['variant'];
</script>

<script lang="ts">
	import { Progress as ProgressPrimitive } from 'bits-ui';
	import { cn, type WithoutChildrenOrChild } from '#lib/utils.js';

	let {
		ref = $bindable(null),
		class: className,
		max = 100,
		value,
		variant = 'default',
		...restProps
	}: WithoutChildrenOrChild<ProgressPrimitive.RootProps> & { variant?: ProgressVariant } = $props();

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
			class={cn(
				progressVariants({ variant }),
				'animate-progress-indeterminate absolute inset-y-0 w-2/5 rounded-full'
			)}
		></div>
	{:else}
		<div
			data-slot="progress-indicator"
			class={cn(progressVariants({ variant }), 'size-full flex-1 transition-all')}
			style="transform: translateX(-{100 - (100 * (value ?? 0)) / (max ?? 1)}%)"
		></div>
	{/if}
</ProgressPrimitive.Root>
