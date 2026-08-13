<script lang="ts" generics="T extends string = string">
	import type { HTMLSelectAttributes } from 'svelte/elements';
	import type { Snippet } from 'svelte';
	import { cn, type WithElementRef } from '$lib/utils.js';
	import type { SelectOption } from './types';

	// Minimal styled native <select> — the single source for the dropdown look the
	// settings editors share (was three copy-pasted class strings, one of them
	// visually divergent). Accepts the same props as a native select plus the
	// <option> children; supports both `bind:value` and `value=`/`onchange=`.
	//
	// `options` is the shorthand a fixed list should use: it renders the rows AND
	// types `onvalue` to that list's own values, so the call site neither repeats
	// the markup nor casts `e.currentTarget.value` back to its union. `children`
	// stays for the lists that interleave something else — an optgroup, or a
	// "Custom…" row appended after a generated set.
	let {
		ref = $bindable(null),
		value = $bindable(),
		options,
		onvalue,
		onchange,
		class: className,
		children,
		...restProps
	}: WithElementRef<Omit<HTMLSelectAttributes, 'value' | 'onchange'>> & {
		value?: T;
		options?: readonly SelectOption<T>[];
		/** The chosen value, already narrowed to `options`' union. */
		onvalue?: (value: T) => void;
		onchange?: HTMLSelectAttributes['onchange'];
		children?: Snippet;
	} = $props();
</script>

<select
	bind:this={ref}
	bind:value
	data-slot="select"
	onchange={(event) => {
		onvalue?.(event.currentTarget.value as T);
		// Both fire: `onvalue` is the shorthand, `onchange` is still the escape
		// hatch for a caller that needs the event itself.
		onchange?.(event);
	}}
	class={cn(
		'dark:bg-input/30 border-input focus-visible:border-ring focus-visible:ring-ring/50',
		'h-8 rounded-lg border bg-transparent px-2.5 py-1 text-base transition-colors focus-visible:ring-3',
		'md:text-sm w-full min-w-0 cursor-pointer outline-none',
		'disabled:pointer-events-none disabled:cursor-not-allowed disabled:opacity-50',
		className
	)}
	{...restProps}
>
	{#each options ?? [] as option (option.value)}
		<option value={option.value} disabled={option.disabled}>{option.label}</option>
	{/each}
	{@render children?.()}
</select>
