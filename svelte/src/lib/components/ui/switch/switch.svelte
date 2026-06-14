<script lang="ts">
	// shadcn-style switch over bits-ui (mirrors the ui/button wrapper pattern).
	import { Switch as SwitchPrimitive } from 'bits-ui';
	import { cn } from '$lib/utils.js';

	let {
		checked = $bindable(false),
		disabled = false,
		class: className,
		onCheckedChange
	}: {
		checked?: boolean;
		disabled?: boolean;
		class?: string;
		onCheckedChange?: (checked: boolean) => void;
	} = $props();
</script>

<SwitchPrimitive.Root
	bind:checked
	{disabled}
	{onCheckedChange}
	data-slot="switch"
	class={cn(
		'focus-visible:ring-ring/50 data-[state=checked]:bg-primary data-[state=unchecked]:bg-input peer inline-flex h-5 w-9 shrink-0 cursor-pointer items-center rounded-full border border-transparent transition-colors focus-visible:ring-3 focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-50',
		className
	)}
>
	<SwitchPrimitive.Thumb
		class="bg-background pointer-events-none block size-4 rounded-full shadow-lg ring-0 transition-transform data-[state=checked]:translate-x-4 data-[state=unchecked]:translate-x-0"
	/>
</SwitchPrimitive.Root>
