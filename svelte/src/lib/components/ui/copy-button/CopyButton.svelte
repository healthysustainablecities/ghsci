<script lang="ts">
	import type { ComponentProps, Snippet } from 'svelte';
	import { onDestroy } from 'svelte';
	import { toast } from 'svelte-sonner';
	import { Button } from '#lib/components/ui/button/index.js';
	import { cn } from '#lib/utils.js';
	import * as m from '#lib/paraglide/messages.js';

	// Copies, and says so where it was pressed. The label and "Copied" share one cell, so
	// the button never changes width.
	let {
		text,
		children,
		variant = 'outline',
		size = 'sm',
		...rest
	}: Omit<ComponentProps<typeof Button>, 'onclick' | 'href' | 'children'> & {
		/** What is copied, read when pressed. */
		text: string | (() => string);
		children: Snippet;
	} = $props();

	let copied = $state(false);
	let forget: ReturnType<typeof setTimeout> | undefined;
	onDestroy(() => clearTimeout(forget));

	async function copy() {
		try {
			await navigator.clipboard.writeText(typeof text === 'string' ? text : text());
		} catch {
			toast.error(m.copy_failed());
			return;
		}
		copied = true;
		clearTimeout(forget);
		forget = setTimeout(() => (copied = false), 1500);
	}
</script>

<Button {variant} {size} {...rest} onclick={copy}>
	<span class="inline-grid items-center justify-items-center">
		<span
			class={cn('col-start-1 row-start-1 inline-flex items-center gap-1.5', copied && 'invisible')}
		>
			{@render children()}
		</span>
		<span class={cn('col-start-1 row-start-1', !copied && 'invisible')} aria-hidden={!copied}>
			{m.copy_done()}
		</span>
	</span>
</Button>
<span class="sr-only" role="status">{copied ? m.copy_done() : ''}</span>
