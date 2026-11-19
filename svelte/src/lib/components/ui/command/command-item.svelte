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

<CommandPrimitive.Item
	data-slot="command-item"
	class={cn(
		'data-[selected]:bg-accent data-[selected]:text-accent-foreground relative flex cursor-default items-center gap-2 rounded-sm px-2 py-1.5 text-sm outline-hidden select-none data-[disabled]:pointer-events-none data-[disabled]:opacity-50',
		className
	)}
	{...restProps}
>
	{@render children()}
</CommandPrimitive.Item>
