<script lang="ts">
	import { MapPin } from '@lucide/svelte';
	import { STUDY_AREA } from '#lib/colours/index.js';
	import * as m from '#lib/paraglide/messages.js';

	// A project's study area drawn small: the outline the server draws once per
	// data preparation (an SVG path in a 160 x 100 box), in the region colour every
	// map uses. A pin until the project's data has been prepared.
	let { path, name }: { path: string | null | undefined; name: string } = $props();
</script>

{#if path}
	<svg
		viewBox="0 0 160 100"
		class="size-full"
		role="img"
		aria-label={m.project_outline_label({ name })}
	>
		<path
			d={path}
			fill={STUDY_AREA}
			fill-opacity="0.14"
			fill-rule="evenodd"
			stroke={STUDY_AREA}
			stroke-width="1.5"
			stroke-linejoin="round"
			vector-effect="non-scaling-stroke"
		/>
	</svg>
{:else}
	<div class="text-muted-foreground flex size-full items-center justify-center">
		<MapPin class="size-5" aria-hidden="true" />
	</div>
{/if}
