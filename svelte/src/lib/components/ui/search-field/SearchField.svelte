<script lang="ts">
	import { Search } from '@lucide/svelte';
	import type { Snippet } from 'svelte';
	import type { HTMLInputAttributes } from 'svelte/elements';
	import { cn } from '#lib/utils.js';

	// One look for every search box. A list driven by the arrow keys passes its own
	// `Command.Input` as `input`; the rest type into the one here.
	let {
		value = $bindable(''),
		ref = $bindable(null),
		label,
		input,
		trailing,
		slash = false,
		class: className,
		...rest
	}: Omit<HTMLInputAttributes, 'type' | 'value' | 'class' | 'aria-label'> & {
		value?: string;
		ref?: HTMLInputElement | null;
		/** Its name for a screen reader; not needed with an `input` that has one. */
		label?: string;
		input?: Snippet;
		/** At the end of the field: a key hint, a spinner. */
		trailing?: Snippet;
		/** "/" focuses it from anywhere outside a text field, and it says so. */
		slash?: boolean;
		class?: string;
	} = $props();

	function onKey(event: KeyboardEvent) {
		if (!slash || event.key !== '/' || !ref?.offsetParent) return;
		if ((event.target as HTMLElement).closest('input, textarea, [contenteditable]')) return;
		event.preventDefault();
		ref.focus();
	}
</script>

<svelte:window onkeydown={onKey} />

<label
	data-slot="search-field"
	class={cn(
		'border-input bg-background focus-within:border-ring focus-within:ring-ring flex h-9 shrink-0 items-center gap-2 rounded-lg border px-2.5 text-sm transition-colors focus-within:ring-2 pointer-coarse:h-11',
		className
	)}
>
	<Search class="text-muted-foreground size-4 shrink-0" aria-hidden="true" />
	{#if input}
		{@render input()}
	{:else}
		<input
			bind:this={ref}
			type="search"
			bind:value
			aria-label={label}
			class="placeholder:text-muted-foreground h-full w-full min-w-0 flex-1 bg-transparent outline-hidden [&::-webkit-search-cancel-button]:hidden"
			{...rest}
		/>
	{/if}
	{@render trailing?.()}
	{#if slash}
		<kbd class="text-muted-foreground rounded border px-1.5 text-[0.6875rem]" aria-hidden="true">
			/
		</kbd>
	{/if}
</label>
