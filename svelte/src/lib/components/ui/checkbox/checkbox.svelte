<script lang="ts">
	// shadcn-style checkbox over bits-ui (mirrors the ui/switch wrapper pattern), with its
	// name beside it when `label` gives one.
	import { Checkbox as CheckboxPrimitive, type WithoutChildrenOrChild } from 'bits-ui';
	import { Check, Minus } from '@lucide/svelte';
	import { cn } from '#lib/utils.js';

	let {
		checked = $bindable(false),
		label,
		lang,
		class: className,
		...restProps
	}: WithoutChildrenOrChild<CheckboxPrimitive.RootProps> & { label?: string } = $props();
</script>

{#snippet box()}
	<CheckboxPrimitive.Root
		bind:checked
		data-slot="checkbox"
		class={cn(
			'border-input data-[state=checked]:bg-primary data-[state=checked]:text-primary-foreground data-[state=checked]:border-primary data-[state=indeterminate]:border-primary data-[state=indeterminate]:text-primary focus-visible:border-ring focus-visible:ring-ring peer flex size-4 shrink-0 cursor-pointer items-center justify-center rounded-[4px] border bg-transparent transition-colors focus-visible:ring-2 focus-visible:outline-hidden disabled:cursor-not-allowed disabled:opacity-50',
			className
		)}
		{...restProps}
	>
		{#snippet children({ checked: isChecked, indeterminate })}
			<span class="flex items-center justify-center text-current">
				{#if indeterminate}
					<Minus class="size-3" />
				{:else if isChecked}
					<Check class="size-3" />
				{/if}
			</span>
		{/snippet}
	</CheckboxPrimitive.Root>
{/snippet}

{#if label}
	<label
		class="hover:bg-accent flex items-center gap-3 rounded-md px-1.5 py-1.5 text-sm pointer-coarse:min-h-11"
	>
		{@render box()}
		<span class="min-w-0" {lang}>{label}</span>
	</label>
{:else}
	{@render box()}
{/if}
