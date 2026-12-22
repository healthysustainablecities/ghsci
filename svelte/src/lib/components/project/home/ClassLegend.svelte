<script lang="ts">
	// The legend of the profile map: its classes, each named under its colour, and the
	// squares whose search ended without a result.
	import * as m from '#lib/paraglide/messages.js';
	import { themeStore } from '#lib/stores/theme.svelte.js';
	import { distance, MAP_INK } from './profile.js';

	let {
		title,
		bands,
		ramp,
		mark = null,
		horizon = null,
		streets = false
	}: {
		title: string;
		bands: string[];
		ramp: string[];
		/** The benchmark, over the start of the class it opens. */
		mark?: { at: number; label: string } | null;
		/** The map draws the squares with no result, whose search went this far (metres). */
		horizon?: number | null;
		/** Squares with no street are left uncoloured. */
		streets?: boolean;
	} = $props();
	const classes = $derived([
		...bands.map((band, index) => ({ band, colour: ramp[index] })),
		...(horizon === null
			? []
			: [
					{
						band: m.address_beyond({ distance: distance(horizon) }),
						colour: MAP_INK[themeStore.resolved].noResult
					}
				])
	]);
</script>

<p class="text-xs font-semibold">{title}</p>
{#if mark}
	<p
		class="text-muted-foreground mt-1 -mb-1.5 flex w-max -translate-x-1/2 flex-col items-center text-[0.6875rem] leading-tight whitespace-nowrap"
		style:margin-left="{(mark.at / classes.length) * 100}%"
	>
		{mark.label}
		<span
			aria-hidden="true"
			class="border-t-foreground size-0 border-4 border-b-0 border-transparent"
		></span>
	</p>
{/if}
<ul
	class="mt-1.5 grid gap-0.5"
	style:grid-template-columns="repeat({classes.length}, minmax(0, 1fr))"
>
	{#each classes as { band, colour } (colour)}
		<li class="text-muted-foreground text-[0.6875rem] whitespace-nowrap tabular-nums">
			<span class="mb-0.5 block h-2" style:background-color={colour}></span>
			{band}
		</li>
	{/each}
</ul>
{#if streets}
	<p class="text-muted-foreground mt-1 hidden text-[0.6875rem] md:block">
		{m.about_blank_squares()}
	</p>
{/if}
