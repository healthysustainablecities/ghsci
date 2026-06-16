<script lang="ts">
	import type { HTMLSelectAttributes } from 'svelte/elements';
	import type { Snippet } from 'svelte';
	import { cn, type WithElementRef } from '$lib/utils.js';

	// Minimal styled native <select> — the single source for the dropdown look the
	// settings editors share (was three copy-pasted class strings, one of them
	// visually divergent). Accepts the same props as a native select plus the
	// <option> children; supports both `bind:value` and `value=`/`onchange=`.
	let {
		ref = $bindable(null),
		value = $bindable(),
		class: className,
		children,
		...restProps
	}: WithElementRef<HTMLSelectAttributes> & { children?: Snippet } = $props();
</script>

<select
	bind:this={ref}
	bind:value
	data-slot="select"
	class={cn(
		'dark:bg-input/30 border-input focus-visible:border-ring focus-visible:ring-ring/50',
		'h-8 rounded-lg border bg-transparent px-2.5 py-1 text-base transition-colors focus-visible:ring-3',
		'md:text-sm w-full min-w-0 cursor-pointer outline-none',
		'disabled:pointer-events-none disabled:cursor-not-allowed disabled:opacity-50',
		className
	)}
	{...restProps}
>
	{@render children?.()}
</select>
