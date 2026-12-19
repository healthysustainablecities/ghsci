<script lang="ts">
	// The look of a checkbox, for a row that is itself the control (an option with
	// aria-checked). A real checkbox button inside an option is nested interactive.
	import { Check } from '@lucide/svelte';
	import { cn } from '#lib/utils.js';

	let { checked = false, class: className }: { checked?: boolean; class?: string } = $props();
</script>

<span
	aria-hidden="true"
	data-state={checked ? 'checked' : 'unchecked'}
	class={cn(
		'border-input data-[state=checked]:bg-primary data-[state=checked]:text-primary-foreground data-[state=checked]:border-primary flex size-4 shrink-0 items-center justify-center rounded-[4px] border',
		className
	)}
>
	{#if checked}<Check class="size-3" />{/if}
</span>
