<script lang="ts">
	import { type ComponentProps } from 'svelte';
	import DeferredComponent from '#lib/components/DeferredComponent.svelte';
	import { Skeleton } from '#lib/components/ui/skeleton/index.js';
	import type AnalysisRailImplementation from './AnalysisRailImplementation.svelte';

	type Props = ComponentProps<typeof AnalysisRailImplementation>;
	let props: Props = $props();
</script>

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
