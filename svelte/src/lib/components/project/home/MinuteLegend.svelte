<script lang="ts">
	// The legend of a walking map: its bands in minutes, and the two marks every such
	// map carries.
	import * as m from '#lib/paraglide/messages.js';
	import { themeStore } from '#lib/stores/theme.svelte.js';
	import { MAP_INK, MINUTE_BANDS, MINUTE_RAMP } from './profile.js';

	let { title, subtitle }: { title: string; subtitle: string } = $props();
	const ink = $derived(MAP_INK[themeStore.resolved]);
</script>

<p class="text-xs font-semibold">{title}</p>
<p class="text-muted-foreground text-xs">{subtitle}</p>
<ul class="mt-2 grid grid-cols-6 gap-0.5">
	{#each MINUTE_BANDS as band, index (band)}
		<li class="text-muted-foreground text-[0.6875rem] whitespace-nowrap tabular-nums">
			<span class="mb-0.5 block h-2.5" style:background-color={MINUTE_RAMP[index]}></span>
			{band}
		</li>
	{/each}
</ul>
<ul class="mt-1.5 flex flex-wrap gap-x-4 text-xs">
	<li class="flex items-center gap-1.5">
		<span class="size-3 rounded-xs" style:background-color={ink.noResult}></span>
		{m.profile_no_route()}
	</li>
	<li class="flex items-center gap-1.5">
		<span class="w-3.5 border-t-2" style:border-color={ink.outline}></span>
		{m.profile_study_area()}
	</li>
</ul>
