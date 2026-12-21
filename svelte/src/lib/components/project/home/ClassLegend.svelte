<script lang="ts">
	// The legend of a profile map: its classes, each named under its colour, and the
	// marks the map carries besides them.
	import * as m from '#lib/paraglide/messages.js';
	import { themeStore } from '#lib/stores/theme.svelte.js';
	import { MAP_INK, noResult } from './profile.js';

	let {
		title,
		subtitle,
		bands,
		ramp,
		horizon = null
	}: {
		title: string;
		subtitle: string;
		bands: string[];
		ramp: string[];
		/** The map draws the squares with no result, whose search went this far (metres). */
		horizon?: number | null;
	} = $props();
	const ink = $derived(MAP_INK[themeStore.resolved]);
</script>

<p class="text-xs font-semibold">{title}</p>
<p class="text-muted-foreground text-xs">{subtitle}</p>
<ul class="mt-2 grid gap-0.5" style:grid-template-columns="repeat({bands.length}, minmax(0, 1fr))">
	{#each bands as band, index (band)}
		<li class="text-muted-foreground text-[0.6875rem] whitespace-nowrap tabular-nums">
			<span class="mb-0.5 block h-2.5" style:background-color={ramp[index]}></span>
			{band}
		</li>
	{/each}
</ul>
<ul class="mt-1.5 flex flex-wrap gap-x-4 text-xs">
	{#if horizon !== null}
		<li class="flex items-center gap-1.5">
			<span class="size-3 rounded-xs" style:background-color={ink.noResult}></span>
			{noResult(horizon)}
		</li>
	{/if}
	<li class="flex items-center gap-1.5">
		<span class="w-3.5 border-t-2" style:border-color={ink.outline}></span>
		{m.profile_study_area()}
	</li>
</ul>
