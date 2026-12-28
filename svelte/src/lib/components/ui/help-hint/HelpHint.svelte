<script lang="ts">
	// Just-in-time contextual help: a small info icon that opens a short text
	// popover. Drop it beside a section heading or a tricky field. Copy comes from
	// the inlang messages (pass the resolved string), so it's translatable.
	import { Info } from '@lucide/svelte';
	import * as Popover from '#lib/components/ui/popover/index.js';
	import * as m from '#lib/paraglide/messages.js';

	let { content, title }: { content: string; title?: string } = $props();
</script>

<Popover.Root>
	<Popover.Trigger
		type="button"
		aria-label={m.help_more_information()}
		title={m.help_more_information()}
		class="text-muted-foreground hover:text-foreground focus-visible:ring-ring inline-flex size-5 items-center justify-center rounded-full outline-hidden focus-visible:ring-2"
	>
		<Info class="size-3.5" />
	</Popover.Trigger>
	<Popover.Content align="start" sideOffset={6} class="w-72 rounded-lg p-3 text-sm">
		{#if title}
			<p class="mb-1 font-medium">{title}</p>
		{/if}
		<p class="text-muted-foreground leading-relaxed">{content}</p>
	</Popover.Content>
</Popover.Root>
