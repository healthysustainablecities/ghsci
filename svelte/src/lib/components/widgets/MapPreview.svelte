<script lang="ts">
	import type { ComponentProps } from 'svelte';
	import DeferredComponent from '#lib/components/DeferredComponent.svelte';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { cn } from '#lib/utils.js';
	import type MapPreviewImplementation from './MapPreviewImplementation.svelte';

	// MapLibre loads only once a page actually shows a map: the overview, data and
	// region pages keep it out of their initial bundle.
	type Props = ComponentProps<typeof MapPreviewImplementation>;
	let props: Props = $props();
</script>

<DeferredComponent
	load={() => import('./MapPreviewImplementation.svelte')}
	{props}
	failureTitle={m.boundary_map_preview_failed()}
>
	{#snippet pending()}
		<div class={cn('bg-card relative h-full min-h-[420px] w-full rounded-lg border', props.class)}>
			<LoadingState size="over" message={m.map_loading()} />
		</div>
	{/snippet}
</DeferredComponent>
