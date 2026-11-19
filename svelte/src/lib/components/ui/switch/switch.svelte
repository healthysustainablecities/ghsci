<script lang="ts">
	// shadcn-style switch over bits-ui (mirrors the ui/checkbox wrapper pattern).
	// A switch shows no text of its own, so its type demands a name: an
	// `aria-label`, or `aria-labelledby` pointing at the visible label.
	import { Switch as SwitchPrimitive, type WithoutChildrenOrChild } from 'bits-ui';
	import { cn } from '#lib/utils.js';

	type Name = { 'aria-label': string } | { 'aria-labelledby': string };

	let {
		checked = $bindable(false),
		class: className,
		...restProps
	}: WithoutChildrenOrChild<SwitchPrimitive.RootProps> & Name = $props();
</script>

<SwitchPrimitive.Root
	bind:checked
	data-slot="switch"
	class={cn(
		'focus-visible:ring-ring data-[state=checked]:bg-primary data-[state=unchecked]:bg-input peer inline-flex h-5 w-9 shrink-0 cursor-pointer items-center rounded-full border border-transparent transition-colors focus-visible:ring-2 focus-visible:outline-hidden disabled:cursor-not-allowed disabled:opacity-50',
		className
	)}
	{...restProps}
>
	<SwitchPrimitive.Thumb
		class="bg-background pointer-events-none block size-4 rounded-full shadow-lg ring-0 transition-transform data-[state=checked]:translate-x-4 data-[state=unchecked]:translate-x-0"
	/>
</SwitchPrimitive.Root>
