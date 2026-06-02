<script lang="ts">
	import type { Snippet } from 'svelte';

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
		<div
			role="alert"
			class="border-destructive/40 bg-destructive/10 text-destructive rounded-md border px-4 py-3 text-sm"
		>
			{error}
		</div>
	{/if}

	{@render children()}
</section>
