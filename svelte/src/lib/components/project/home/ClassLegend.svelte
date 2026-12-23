<script lang="ts">
	// The legend of the profile map: its classes, each named under its colour, and the
	// squares whose walk is past the search.
	import * as m from '#lib/paraglide/messages.js';
	import { distance } from './profile.js';

	let {
		title,
		bands,
		ramp,
		beyond,
		mark = null,
		horizon = null,
		streets = false
	}: {
		title: string;
		bands: string[];
		ramp: string[];
		beyond: string;
		/** The benchmark: `at` classes along the legend, a whole number where one starts. */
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
						colour: beyond
					}
				])
	]);
</script>

<p class="text-xs font-semibold">{title}</p>
{#if mark}
	{@const along = (mark.at / classes.length) * 100}
	<!-- The words shift by as much of their own width, so they stay over the legend. -->
	<p
		class="text-muted-foreground mt-1 w-max max-w-full text-[0.6875rem] leading-tight"
		style:margin-left="{along}%"
		style:transform="translateX(-{along}%)"
		style:text-align={along === 100 ? 'end' : 'start'}
	>
		{mark.label}
	</p>
	<span
		aria-hidden="true"
		class="border-t-foreground -mb-1.5 block size-0 -translate-x-1/2 border-4 border-b-0 border-transparent"
		style:margin-left="{along}%"
	></span>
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
