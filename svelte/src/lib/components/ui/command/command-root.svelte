<script lang="ts">
	import { Command as CommandPrimitive } from 'bits-ui';
	import { cn } from '#lib/utils.js';
	import type { Snippet } from 'svelte';

	let {
		class: className,
		children,
		...restProps
	}: { class?: string; children: Snippet; [key: string]: unknown } = $props();
</script>

<CommandPrimitive.Root
	data-slot="command"
	class={cn('flex flex-col overflow-hidden', className)}
	{...restProps}
>
	{@render children()}
</CommandPrimitive.Root>
