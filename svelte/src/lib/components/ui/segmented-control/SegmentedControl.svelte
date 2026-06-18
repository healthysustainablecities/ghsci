<script lang="ts">
	import type { Component } from 'svelte';
	import { ToggleGroup } from 'bits-ui';
	import { cn } from '$lib/utils';

	export type SegmentedControlItem = {
		value: string;
		label: string;
		icon?: Component;
		disabled?: boolean;
	};

	let {
		value = $bindable(''),
		items,
		label = 'Options',
		disabled = false,
		class: className,
		onValueChange
	}: {
		value?: string;
		items: SegmentedControlItem[];
		label?: string;
		disabled?: boolean;
		class?: string;
		onValueChange?: (value: string) => void;
	} = $props();

	function handleValueChange(next: string): void {
		if (!next) return;
		value = next;
		onValueChange?.(next);
	}
</script>

<ToggleGroup.Root
	type="single"
	bind:value
	{disabled}
	aria-label={label}
	onValueChange={handleValueChange}
	data-slot="segmented-control"
	class={cn('bg-muted/40 grid rounded-xl border p-1', className)}
>
	{#each items as item (item.value)}
		{@const Icon = item.icon}
		<ToggleGroup.Item
			value={item.value}
			disabled={item.disabled}
			data-slot="segmented-control-item"
			class="data-[state=on]:bg-background data-[state=on]:text-foreground data-[state=on]:shadow-sm text-muted-foreground hover:bg-background/70 hover:text-foreground focus-visible:ring-ring/50 inline-flex h-8 min-w-0 items-center justify-center gap-1.5 rounded-lg px-3 text-sm font-medium whitespace-nowrap outline-none transition-colors focus-visible:ring-3 disabled:pointer-events-none disabled:opacity-50"
		>
			{#if Icon}
				<Icon class="size-3.5 shrink-0" />
			{/if}
			<span class="truncate">{item.label}</span>
		</ToggleGroup.Item>
	{/each}
</ToggleGroup.Root>
