<script lang="ts">
	import type { Snippet } from 'svelte';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { HelpHint } from '#lib/components/ui/help-hint/index.js';
	import * as m from '#lib/paraglide/messages.js';

	// Shared chrome for every Settings section: title/description + a consistent
	// RFC-9457 error banner. Each section provides only its editor body — the
	// layout + error display are written once here. An optional `hint` renders a
	// contextual help popover beside the title (just-in-time guidance).
	let {
		title,
		description,
		hint,
		error = null,
		children
	}: {
		title: string;
		description?: string;
		hint?: string;
		error?: string | null;
		children: Snippet;
	} = $props();
</script>

<section class="space-y-6">
	<header>
		<div class="flex items-center gap-1.5">
			<h1 class="text-2xl font-semibold tracking-tight">{title}</h1>
			{#if hint}
				<HelpHint content={hint} {title} class="pointer-coarse:-my-2.5" />
			{/if}
		</div>
		{#if description}
			<p class="text-muted-foreground mt-1 text-sm">{description}</p>
		{/if}
	</header>

	{#if error}
		<InlineMessage variant="error" title={m.settings_error_title()} description={error} />
	{/if}

	{@render children()}
</section>
