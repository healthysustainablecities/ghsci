<script lang="ts">
	import { type ComponentProps } from 'svelte';
	import DeferredComponent from '#lib/components/DeferredComponent.svelte';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import type ResultsMapImplementation from './ResultsMapImplementation.svelte';

	type Props = ComponentProps<typeof ResultsMapImplementation>;
	let props: Props = $props();
</script>

<DeferredComponent
	load={() => import('./ResultsMapImplementation.svelte')}
	{props}
	failureTitle={m.boundary_map_failed()}
>
	{#snippet pending()}
		<div class="bg-card relative h-full w-full">
			<LoadingState size="over" message={m.map_loading()} />
		</div>
	{/snippet}
</DeferredComponent>
