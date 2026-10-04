<script lang="ts">
	import { DropdownMenu as DropdownMenuPrimitive } from 'bits-ui';
	import { cn } from '#lib/utils.js';

	let { class: className }: { class?: string } = $props();
</script>

<DropdownMenuPrimitive.Separator
	data-slot="dropdown-menu-separator"
	class={cn('bg-border my-1 h-px', className)}
/>
