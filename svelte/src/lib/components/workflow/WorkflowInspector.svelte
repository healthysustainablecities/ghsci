<script lang="ts">
	import { type ComponentProps } from 'svelte';
	import DeferredComponent from '#lib/components/DeferredComponent.svelte';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import type WorkflowInspectorImplementation from './WorkflowInspectorImplementation.svelte';

	type Props = ComponentProps<typeof WorkflowInspectorImplementation>;
	let props: Props = $props();
</script>

{#if props.open}
	<DeferredComponent
		load={() => import('./WorkflowInspectorImplementation.svelte')}
		{props}
		failureTitle="Workflow details failed to load"
	>
		{#snippet pending()}
			<aside
				class="bg-card absolute inset-0 z-30 flex min-h-0 flex-col border-l sm:static sm:w-96 sm:shrink-0"
				aria-label={`${props.title ?? 'Workflow'} details`}
			>
				<LoadingState message="Loading workflow details…" />
			</aside>
		{/snippet}
	</DeferredComponent>
{/if}
