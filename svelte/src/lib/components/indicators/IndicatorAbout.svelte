<script lang="ts">
	// ⓘ beside an indicator's name: what it measures, its unit and grain, and how
	// the figure was formed, on demand. One control wherever an indicator is named
	// (the Analysis legend, the Overview's city summary), so the explanation reads
	// and behaves the same everywhere and the name can stay one line.
	import { Info } from '@lucide/svelte';
	import * as Popover from '#lib/components/ui/popover/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { cn } from '#lib/utils.js';

	let {
		label,
		about,
		notes = [],
		class: className = ''
	}: {
		label: string;
		about: { summary: string; detail: string; basis: string };
		/** Extra lines under the definition, e.g. that the values are out of date. */
		notes?: string[];
		/** Placement only, e.g. inline at the end of a name that wraps. */
		class?: string;
	} = $props();
</script>

<Popover.Root>
	<Popover.Trigger
		aria-label={m.legend_about({ label })}
		title={m.legend_about({ label })}
		data-testid="indicator-about"
		class={cn(
			'text-muted-foreground hover:text-accent-foreground hover:bg-accent focus-visible:ring-ring flex size-6 shrink-0 items-center justify-center rounded-md outline-hidden focus-visible:ring-2',
			className
		)}
	>
		<Info class="size-3.5" />
	</Popover.Trigger>
	<Popover.Content side="top" align="start" sideOffset={6} class="w-72 space-y-1.5 p-3">
		<p class="text-sm font-medium">{label}</p>
		<p class="text-muted-foreground text-xs">{about.summary}</p>
		<p class="text-muted-foreground text-2xs">{about.detail}</p>
		{#if about.basis}
			<p class="text-muted-foreground text-2xs">{about.basis}</p>
		{/if}
		{#each notes as note (note)}
			<p class="text-muted-foreground text-2xs">{note}</p>
		{/each}
	</Popover.Content>
</Popover.Root>
