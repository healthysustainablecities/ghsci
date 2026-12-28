<script lang="ts">
	import { cn } from '#lib/utils.js';
	import type { HTMLAttributes } from 'svelte/elements';

	let {
		class: className,
		...restProps
	}: Omit<HTMLAttributes<HTMLDivElement>, 'children'> = $props();
</script>

<div
	data-slot="skeleton"
	class={cn('bg-muted rounded-md animate-pulse appear-late', className)}
	{...restProps}
></div>
