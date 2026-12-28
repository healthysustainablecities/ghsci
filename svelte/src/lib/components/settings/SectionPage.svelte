<script lang="ts">
	import type { Snippet } from 'svelte';
	import { cn } from '#lib/utils.js';

	// A page of the Settings frame, a project's or the user's own: its name over its body.
	let {
		title,
		description,
		wide = false,
		children
	}: { title: string; description?: string; wide?: boolean; children: Snippet } = $props();
</script>

<section class={cn('space-y-6', !wide && 'max-w-2xl')}>
	<header>
		<h1 class="text-2xl font-semibold tracking-tight">{title}</h1>
		{#if description}<p class="text-muted-foreground mt-1 text-sm">{description}</p>{/if}
	</header>
	{@render children()}
</section>
