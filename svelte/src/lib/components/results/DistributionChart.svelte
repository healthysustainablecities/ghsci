<script lang="ts">
	import { type ComponentProps } from 'svelte';
	import DeferredComponent from '$lib/components/DeferredComponent.svelte';
	import { Skeleton } from '$lib/components/ui/skeleton';
	import type DistributionChartImplementation from './DistributionChartImplementation.svelte';

	type Props = ComponentProps<typeof DistributionChartImplementation>;
	let props: Props = $props();
</script>

<DeferredComponent
	load={() => import('./DistributionChartImplementation.svelte')}
	{props}
	failureTitle="Distribution failed to load"
>
	{#snippet pending()}<Skeleton class="h-32 w-full rounded-lg" />{/snippet}
</DeferredComponent>
