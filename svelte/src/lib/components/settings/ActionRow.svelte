<script lang="ts">
	import type { Snippet } from 'svelte';
	import { cn } from '#lib/utils.js';

	// One thing a maintenance page can do: what it is, what it does, and its button.
	let {
		title,
		description,
		note,
		class: className,
		children
	}: {
		title: string;
		description: string;
		/** Why there is nothing to do. */
		note?: string;
		class?: string;
		/** The button. */
		children: Snippet;
	} = $props();
</script>

<div class={cn('flex items-start justify-between gap-4', className)}>
	<div class="space-y-1">
		<p class="text-sm font-medium">{title}</p>
		<p class="text-muted-foreground text-xs">{description}</p>
		{#if note}<p class="text-muted-foreground/70 text-xs italic">{note}</p>{/if}
	</div>
	{@render children()}
</div>
