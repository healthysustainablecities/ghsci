<script lang="ts">
	// Over a phone's map: the bar that names what the map shows and opens the list to
	// choose from, in a sheet. Analysis and the Overview share it.
	import { ChevronDown } from '@lucide/svelte';
	import type { Snippet } from 'svelte';
	import type { HTMLButtonAttributes } from 'svelte/elements';

	let {
		frame,
		children,
		...rest
	}: HTMLButtonAttributes & {
		/** Attributes of the box around the button, such as a tour's anchor. */
		frame?: Record<string, unknown>;
		children: Snippet;
	} = $props();
</script>

<div class="bg-card flex h-11.5 w-full items-center rounded-xl border shadow-md">
	<div class="flex h-full min-w-0 flex-1" {...frame}>
		<button
			type="button"
			class="flex h-full min-w-0 flex-1 items-center gap-2.5 px-3.5 text-left text-sm font-medium"
			{...rest}
		>
			<span class="min-w-0 flex-1 truncate">{@render children()}</span>
			<ChevronDown class="text-muted-foreground size-4" aria-hidden="true" />
		</button>
	</div>
</div>
