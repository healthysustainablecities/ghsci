<script lang="ts">
	import type { Snippet } from 'svelte';
	import { cn } from '#lib/utils.js';

	// A page of the Settings frame, a project's or the user's own: its name over its body.
	let {
		title,
		back,
		description,
		wide = false,
		children
	}: {
		title: string;
		/** The page this one was opened from. */
		back?: { href: string; label: string };
		description?: string;
		wide?: boolean;
		children: Snippet;
	} = $props();
</script>

<section class={cn('space-y-6', !wide && 'max-w-2xl')}>
	<header>
		{#if back}
			<a href={back.href} class="text-muted-foreground hover:text-foreground touch-area text-sm">
				← {back.label}
			</a>
		{/if}
		<h1 class="text-2xl font-semibold tracking-tight">{title}</h1>
		{#if description}<p class="text-muted-foreground mt-1 text-sm">{description}</p>{/if}
	</header>
	{@render children()}
</section>
