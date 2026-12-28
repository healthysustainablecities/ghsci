<script lang="ts">
	// shadcn-style checkbox over bits-ui (mirrors the ui/switch wrapper pattern).
	import { Checkbox as CheckboxPrimitive, type WithoutChildrenOrChild } from 'bits-ui';
	import { Check } from '@lucide/svelte';
	import { cn } from '#lib/utils.js';

	let {
		checked = $bindable(false),
		class: className,
		...restProps
	}: WithoutChildrenOrChild<CheckboxPrimitive.RootProps> = $props();
</script>

<CheckboxPrimitive.Root
	bind:checked
	data-slot="checkbox"
	class={cn(
		'border-input data-[state=checked]:bg-primary data-[state=checked]:text-primary-foreground data-[state=checked]:border-primary focus-visible:border-ring focus-visible:ring-ring peer flex size-4 shrink-0 cursor-pointer items-center justify-center rounded-[4px] border bg-transparent transition-colors focus-visible:ring-2 focus-visible:outline-hidden disabled:cursor-not-allowed disabled:opacity-50',
		className
	)}
	{...restProps}
>
	{#snippet children({ checked: isChecked })}
		<span class="flex items-center justify-center text-current">
			{#if isChecked}
				<Check class="size-3" />
			{/if}
		</span>
	{/snippet}
</CheckboxPrimitive.Root>
