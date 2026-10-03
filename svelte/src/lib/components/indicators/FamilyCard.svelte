<script lang="ts">
	// Shared collapsible "family card" chrome: a bordered card whose header is a
	// full-width toggle button (chevron + caller-supplied `header` snippet) over a
	// collapsible `children` body. One collapse implementation for both the
	// /indicators status view and the /settings/indicators editor.
	import { ChevronDown } from '@lucide/svelte';
	import { cn } from '#lib/utils.js';
	import type { Snippet } from 'svelte';

	let {
		collapsed,
		onToggle,
		header,
		children
	}: {
		collapsed: boolean;
		onToggle: () => void;
		header: Snippet;
		children: Snippet;
	} = $props();
</script>

<section class="bg-card text-card-foreground overflow-hidden rounded-xl border shadow-sm">
	<button
		type="button"
		onclick={onToggle}
		aria-expanded={!collapsed}
		class="hover:bg-accent flex w-full items-center gap-3 px-4 py-3 text-left"
	>
		<ChevronDown
			class={cn(
				'text-muted-foreground size-4 shrink-0 transition-transform',
				collapsed && '-rotate-90'
			)}
		/>
		{@render header()}
	</button>

	{#if !collapsed}
		<div class="border-t">
			{@render children()}
		</div>
	{/if}
</section>
