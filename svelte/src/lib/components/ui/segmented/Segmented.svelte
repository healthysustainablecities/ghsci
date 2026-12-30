<script module lang="ts">
	import type { Component } from 'svelte';

	export type SegmentedOption<V extends string> = {
		value: V;
		label: string;
		icon?: Component;
		/** Shown after the label, e.g. how many items a filter keeps. */
		count?: number;
	};
</script>

<script lang="ts" generics="T extends string">
	import * as RadioGroup from '#lib/components/ui/radio-group/index.js';
	import { cn } from '#lib/utils.js';

	// One-of-N as a row of segments (a theme, a status filter). A radio group, not
	// toggle buttons: screen readers announce "selected, 2 of 3" and arrow keys
	// move within the group, where `aria-pressed` buttons would announce as
	// independent toggles whose selected tint disappears in forced-colors mode.
	let {
		value,
		onValueChange,
		options,
		label,
		class: className
	}: {
		value: T;
		onValueChange: (value: T) => void;
		options: readonly SegmentedOption<T>[];
		label: string;
		class?: string;
	} = $props();
</script>

<RadioGroup.Root
	{value}
	onValueChange={(v) => onValueChange(v as T)}
	orientation="horizontal"
	aria-label={label}
	class={cn('bg-muted/50 inline-flex flex-wrap gap-1 rounded-lg border p-1', className)}
>
	{#each options as option (option.value)}
		<RadioGroup.Item value={option.value}>
			{#snippet child({ props, checked })}
				<button
					{...props}
					class={cn(
						'focus-visible:ring-ring inline-flex items-center gap-2 rounded-md px-3 py-1.5 text-sm pointer-coarse:min-h-11 transition-colors focus-visible:ring-2 focus-visible:outline-hidden',
						checked
							? 'bg-accent text-accent-foreground'
							: 'text-muted-foreground hover:text-foreground'
					)}
				>
					{#if option.icon}
						{const Icon = $derived(option.icon)}
						<Icon class="size-4" aria-hidden="true" />
					{/if}
					{option.label}
					{#if option.count !== undefined}
						<span class="text-xs tabular-nums opacity-75">{option.count}</span>
					{/if}
				</button>
			{/snippet}
		</RadioGroup.Item>
	{/each}
</RadioGroup.Root>
