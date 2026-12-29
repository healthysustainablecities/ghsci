<script lang="ts">
	// What is needed less often, folded under one line. The browser's own <details>.
	import type { Snippet } from 'svelte';
	import * as m from '#lib/paraglide/messages.js';
	import { cn } from '#lib/utils.js';

	let {
		title = m.settings_advanced(),
		open = $bindable(false),
		boxed = false,
		class: className,
		children
	}: {
		title?: string;
		open?: boolean;
		/** A box of its own, whose content reaches its edges, as a list's rows do. */
		boxed?: boolean;
		class?: string;
		children: Snippet;
	} = $props();
</script>

<details bind:open class={cn(boxed ? 'rounded-lg border' : 'border-t pt-3', className)}>
	<summary
		class={cn(
			'text-muted-foreground hover:text-foreground marker:text-muted-foreground cursor-pointer text-sm font-medium',
			boxed && 'px-4 py-3'
		)}
	>
		{title}
	</summary>
	<div class={boxed ? undefined : 'mt-3 space-y-4'}>
		{@render children()}
	</div>
</details>
