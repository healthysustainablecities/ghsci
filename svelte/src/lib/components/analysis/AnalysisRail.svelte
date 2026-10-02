<script lang="ts">
	import { type ComponentProps } from 'svelte';
	import { hasAvailablePanel } from '#lib/analysis/panelAvailability.js';
	import DeferredComponent from '#lib/components/DeferredComponent.svelte';
	import { Skeleton } from '#lib/components/ui/skeleton/index.js';
	import type AnalysisRailImplementation from './AnalysisRailImplementation.svelte';

	type Props = ComponentProps<typeof AnalysisRailImplementation>;
	let props: Props = $props();
</script>

<!-- A workspace with no panel has no rail. Deciding that before loading keeps the
	 placeholder from holding the rail's column open and then handing it back to the
	 map, a layout shift of a fifth of the page. -->
{#if hasAvailablePanel(props.workspace)}
	<DeferredComponent
		load={() => import('./AnalysisRailImplementation.svelte')}
		{props}
		failureTitle="Analysis panel failed to load"
	>
		{#snippet pending()}
			<aside
				class="bg-card hidden w-[23rem] shrink-0 border-r p-3 sm:block"
				aria-label="Loading analysis panel"
			>
				<Skeleton class="h-full min-h-40 w-full rounded-lg" />
			</aside>
		{/snippet}
	</DeferredComponent>
{/if}
