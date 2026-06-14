<script lang="ts">
	// Native color picker wrapped to match the kit. shadcn-svelte has no color
	// primitive, so this is the native `<input type="color">` (every app uses it)
	// styled with the design tokens so the swatch reads as part of the system.
	import type { HTMLInputAttributes } from 'svelte/elements';
	import { cn } from '$lib/utils.js';

	let {
		value = $bindable('#000000'),
		class: className,
		...rest
	}: Omit<HTMLInputAttributes, 'type' | 'value' | 'class'> & {
		value?: string;
		class?: string;
	} = $props();
</script>

<input
	type="color"
	bind:value
	data-slot="color-input"
	class={cn(
		'border-input size-5 shrink-0 cursor-pointer rounded-sm border bg-transparent p-0 [&::-moz-color-swatch]:rounded-[3px] [&::-moz-color-swatch]:border-0 [&::-webkit-color-swatch]:rounded-[3px] [&::-webkit-color-swatch]:border-0 [&::-webkit-color-swatch-wrapper]:p-0',
		className
	)}
	{...rest}
/>
