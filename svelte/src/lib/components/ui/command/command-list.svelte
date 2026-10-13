<script lang="ts">
	import { Command as CommandPrimitive } from 'bits-ui';
	import { cn } from '#lib/utils.js';
	import * as m from '#lib/paraglide/messages.js';
	import type { Snippet } from 'svelte';

	let {
		class: className,
		children,
		...restProps
	}: { class?: string; children: Snippet; [key: string]: unknown } = $props();
</script>

<CommandPrimitive.List
	data-slot="command-list"
	aria-label={m.command_suggestions()}
	class={cn('max-h-80 overflow-y-auto', className)}
	{...restProps}
>
	{@render children()}
</CommandPrimitive.List>
