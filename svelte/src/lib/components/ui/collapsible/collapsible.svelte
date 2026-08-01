<script lang="ts">
	// shadcn-style collapsible over bits-ui (mirrors the ui/switch wrapper pattern).
	//
	// The app's default disclosure is a native <details> — see AdvancedSection.svelte,
	// "free collapse/toggle/keyboard/a11y, no JS state" — and that stays right for the
	// seven uncontrolled ones. This exists for the Analysis rail, whose open state is
	// PERSISTED and driven from outside it: clicking a panel's icon in the collapsed
	// rail must open that specific panel. <details> cannot do that without the JS
	// state the note is avoiding, so the trade is made once, here.
	import { Collapsible as CollapsiblePrimitive } from 'bits-ui';
	import { cn } from '$lib/utils.js';
	import type { Snippet } from 'svelte';

	let {
		open = $bindable(false),
		disabled = false,
		class: className,
		onOpenChange,
		children
	}: {
		open?: boolean;
		disabled?: boolean;
		class?: string;
		onOpenChange?: (open: boolean) => void;
		children: Snippet;
	} = $props();
</script>

<CollapsiblePrimitive.Root
	bind:open
	{disabled}
	{onOpenChange}
	data-slot="collapsible"
	class={cn('min-w-0', className)}
>
	{@render children()}
</CollapsiblePrimitive.Root>
