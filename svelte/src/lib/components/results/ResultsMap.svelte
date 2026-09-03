<script lang="ts">
	import { type ComponentProps } from 'svelte';
	import DeferredComponent from '$lib/components/DeferredComponent.svelte';
	import type ResultsMapImplementation from './ResultsMapImplementation.svelte';

	type Props = ComponentProps<typeof ResultsMapImplementation>;
	let props: Props = $props();
</script>

<DeferredComponent
	load={() => import('./ResultsMapImplementation.svelte')}
	{props}
	failureTitle="Map failed to load"
	loadingMessage="Loading map…"
/>
