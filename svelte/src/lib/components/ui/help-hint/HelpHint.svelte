<script lang="ts">
	// ⓘ beside a name or a heading: the words that explain it, on demand, so the page can
	// stay short.
	import { Info } from '@lucide/svelte';
	import type { Snippet } from 'svelte';
	import * as Popover from '#lib/components/ui/popover/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { cn } from '#lib/utils.js';

	let {
		content,
		title,
		label = m.help_more_information(),
		children,
		class: className,
		...rest
	}: {
		/** The explanation; without one, `children` are all there is. */
		content?: string;
		title?: string;
		/** What the button is called. */
		label?: string;
		/** Finer print under the text. */
		children?: Snippet;
		class?: string;
		[key: string]: unknown;
	} = $props();
</script>

<Popover.Root>
	<Popover.Trigger
		type="button"
		aria-label={label}
		title={label}
		class={cn(
			'text-muted-foreground hover:text-accent-foreground hover:bg-accent focus-visible:ring-ring inline-flex size-6 shrink-0 items-center justify-center rounded-md outline-hidden focus-visible:ring-2 pointer-coarse:size-11',
			className
		)}
		{...rest}
	>
		<Info class="size-3.5" aria-hidden="true" />
	</Popover.Trigger>
	<Popover.Content
		align="start"
		sideOffset={6}
		collisionPadding={14}
		class="w-72 space-y-1.5 p-3 text-sm"
	>
		{#if title}
			<p class="font-medium">{title}</p>
		{/if}
		{#if content}
			<p class="text-muted-foreground leading-relaxed">{content}</p>
		{/if}
		{@render children?.()}
	</Popover.Content>
</Popover.Root>
