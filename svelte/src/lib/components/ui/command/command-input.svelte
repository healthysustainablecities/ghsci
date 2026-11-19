<script lang="ts">
	import { Command as CommandPrimitive } from 'bits-ui';
	import { cn } from '#lib/utils.js';

	let {
		value = $bindable(''),
		class: className,
		...restProps
	}: { value?: string; class?: string; [key: string]: unknown } = $props();
</script>

<CommandPrimitive.Input
	bind:value
	data-slot="command-input"
	class={cn(
		'placeholder:text-muted-foreground w-full bg-transparent outline-hidden disabled:opacity-50',
		className
	)}
	{...restProps}
/>
