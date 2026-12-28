<script lang="ts">
	import type { HTMLInputAttributes, HTMLInputTypeAttribute } from 'svelte/elements';
	import { cn } from '#lib/utils.js';

	let {
		ref = $bindable(null),
		value = $bindable(),
		class: className,
		...restProps
	}: Omit<HTMLInputAttributes, 'type' | 'files'> & {
		/** Not a file: that is `FileDropzone`. */
		type?: Exclude<HTMLInputTypeAttribute, 'file'>;
		ref?: HTMLInputElement | null;
	} = $props();
</script>

<input
	bind:this={ref}
	data-slot="input"
	class={cn(
		'dark:bg-input/30 border-input focus-visible:border-ring focus-visible:ring-ring aria-invalid:ring-destructive/20 dark:aria-invalid:ring-destructive/40 aria-invalid:border-destructive dark:aria-invalid:border-destructive/50 disabled:bg-input/50 dark:disabled:bg-input/80 h-8 pointer-coarse:h-11 rounded-lg border bg-transparent px-2.5 py-1 text-base transition-colors focus-visible:ring-2 aria-invalid:ring-3 md:text-sm placeholder:text-muted-foreground w-full min-w-0 outline-hidden disabled:pointer-events-none disabled:cursor-not-allowed disabled:opacity-50',
		className
	)}
	bind:value
	{...restProps}
/>
