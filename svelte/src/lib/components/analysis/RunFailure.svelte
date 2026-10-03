<script lang="ts">
	import { type ComponentProps } from 'svelte';
	import DeferredComponent from '#lib/components/DeferredComponent.svelte';
	import type RunFailureImplementation from './RunFailureImplementation.svelte';

	type Props = ComponentProps<typeof RunFailureImplementation>;
	let props: Props = $props();
</script>

<DeferredComponent
	load={() => import('./RunFailureImplementation.svelte')}
	{props}
	failureTitle="Diagnostics failed to load"
	loadingMessage="Loading diagnostics…"
/>
