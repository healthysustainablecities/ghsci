<script lang="ts">
	import { Popover as PopoverPrimitive } from 'bits-ui';
	import type { Snippet } from 'svelte';

	let { children, ...restProps }: { children: Snippet; [key: string]: unknown } = $props();
</script>

<PopoverPrimitive.Trigger data-slot="popover-trigger" {...restProps}>
	{@render children()}
</PopoverPrimitive.Trigger>
