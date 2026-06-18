<script lang="ts">
	import type { Snippet } from 'svelte';
	import { InlineMessage } from '$lib/components/ui/inline-message';

	// Shared chrome for every Settings section: title/description + a consistent
	// RFC-9457 error banner. Each section provides only its editor body — the
	// layout + error display are written once here.
	let {
		title,
		description,
		error = null,
		children
	}: {
		title: string;
		description?: string;
		error?: string | null;
		children: Snippet;
	} = $props();
</script>

<section class="space-y-6">
	<header>
		<h1 class="text-2xl font-semibold tracking-tight">{title}</h1>
		{#if description}
			<p class="text-muted-foreground mt-1 text-sm">{description}</p>
		{/if}
	</header>

	{#if error}
		<InlineMessage variant="error" title="Settings error" description={error} />
	{/if}

	{@render children()}
</section>
