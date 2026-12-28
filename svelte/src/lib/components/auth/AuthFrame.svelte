<script lang="ts">
	import type { Snippet } from 'svelte';
	import { Card } from '#lib/components/ui/card/index.js';
	import * as m from '#lib/paraglide/messages.js';

	// What signing in, creating an account, an invitation and a reset have in common: a
	// title, one card, and the way back to signing in.
	let {
		title,
		intro,
		back = false,
		children
	}: { title: string; intro?: string; back?: boolean; children: Snippet } = $props();
</script>

<div class="mx-auto w-full max-w-md space-y-6">
	<div class="space-y-1 text-center">
		<h1 class="text-2xl font-bold tracking-tight">{title}</h1>
		{#if intro}
			<p class="text-muted-foreground text-sm break-words">{intro}</p>
		{/if}
	</div>
	<Card as="div">
		{@render children()}
	</Card>
	{#if back}
		<p class="text-center text-sm"><a class="underline" href="/login">{m.reset_back()}</a></p>
	{/if}
	<p class="text-center text-xs">
		<a class="text-muted-foreground hover:text-foreground underline" href="/accessibility">
			{m.a11y_title()}
		</a>
	</p>
</div>
