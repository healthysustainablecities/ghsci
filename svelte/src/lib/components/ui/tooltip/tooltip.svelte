<script lang="ts">
	// shadcn-style tooltip over bits-ui. Exists for icon-only controls — the
	// collapsed Analysis rail is a column of lucide buttons with no visible label,
	// and a `title=` attribute is not a substitute (no keyboard focus reveal, no
	// styling, inconsistent delay across browsers).
	//
	// Self-contained on purpose: one <Tooltip label="…"> wraps its trigger, rather
	// than making every call site assemble Provider/Root/Trigger/Content.
	import { Tooltip as TooltipPrimitive } from 'bits-ui';
	import { cn } from '$lib/utils.js';
	import type { Snippet } from 'svelte';

	let {
		label,
		side = 'right',
		class: className,
		children
	}: {
		label: string;
		side?: 'top' | 'right' | 'bottom' | 'left';
		class?: string;
		children: Snippet;
	} = $props();
</script>

<TooltipPrimitive.Provider delayDuration={300}>
	<TooltipPrimitive.Root>
		<TooltipPrimitive.Trigger data-slot="tooltip-trigger" class={cn('min-w-0', className)}>
			{@render children()}
		</TooltipPrimitive.Trigger>
		<TooltipPrimitive.Content
			{side}
			sideOffset={6}
			data-slot="tooltip-content"
			class="bg-popover text-popover-foreground z-50 rounded-md border px-2 py-1 text-xs shadow-md"
		>
			{label}
		</TooltipPrimitive.Content>
	</TooltipPrimitive.Root>
</TooltipPrimitive.Provider>
