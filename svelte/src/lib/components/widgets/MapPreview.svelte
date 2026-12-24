<script lang="ts">
	import type { ComponentProps } from 'svelte';
	import DeferredComponent from '#lib/components/DeferredComponent.svelte';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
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
		<div
			class={cn(
				'bg-card relative flex h-full min-h-[420px] w-full items-center justify-center rounded-lg border',
				props.class
			)}
			role="status"
		>
			<span class="appear-late text-muted-foreground flex items-center gap-2 text-sm font-medium">
				<Spinner class="size-4" aria-hidden="true" />
				{m.map_loading()}
			</span>
		</div>
	{/snippet}
</DeferredComponent>
