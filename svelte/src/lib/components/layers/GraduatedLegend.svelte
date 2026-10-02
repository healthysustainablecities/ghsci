<script lang="ts">
	import { type ComponentProps } from 'svelte';
	import DeferredComponent from '#lib/components/DeferredComponent.svelte';
	import { Skeleton } from '#lib/components/ui/skeleton/index.js';
	import type GraduatedLegendImplementation from './GraduatedLegendImplementation.svelte';

	type Props = ComponentProps<typeof GraduatedLegendImplementation>;
	let props: Props = $props();
</script>

<DeferredComponent
	load={() => import('./GraduatedLegendImplementation.svelte')}
	{props}
	failureTitle="Legend failed to load"
>
	{#snippet pending()}<Skeleton class="h-16 w-full rounded-md" />{/snippet}
</DeferredComponent>
