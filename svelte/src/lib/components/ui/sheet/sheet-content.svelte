<script lang="ts">
	// A bottom sheet: bits-ui's Dialog (focus trap, Escape, scroll lock, inert
	// page) drawn from the bottom edge. Only the bottom side exists because only
	// the phone uses it; add sides when something needs one.
	import { Dialog as DialogPrimitive } from 'bits-ui';
	import { cn } from '#lib/utils.js';
	import type { Snippet } from 'svelte';

	let {
		class: className,
		children,
		...restProps
	}: { class?: string; children: Snippet; [key: string]: unknown } = $props();
</script>

<DialogPrimitive.Portal>
	<DialogPrimitive.Overlay
		data-slot="sheet-overlay"
		class="data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=open]:animate-in data-[state=open]:fade-in-0 fixed inset-0 z-50 bg-black/40"
	/>
	<DialogPrimitive.Content
		data-slot="sheet-content"
		class={cn(
			'bg-card text-card-foreground data-[state=closed]:animate-out data-[state=closed]:slide-out-to-bottom data-[state=open]:animate-in data-[state=open]:slide-in-from-bottom fixed inset-x-0 bottom-0 z-50 max-h-[85dvh] overflow-y-auto rounded-t-2xl border-t px-4 pt-2 pb-[max(1.5rem,env(safe-area-inset-bottom))] shadow-xl outline-hidden',
			className
		)}
		{...restProps}
	>
		<span class="bg-border mx-auto mb-3 block h-1.5 w-9 rounded-full" aria-hidden="true"></span>
		{@render children()}
	</DialogPrimitive.Content>
</DialogPrimitive.Portal>
