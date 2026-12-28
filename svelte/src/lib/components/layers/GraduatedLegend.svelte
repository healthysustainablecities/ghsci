<script lang="ts" module>
	const loadLegend = () => import('./GraduatedLegendImplementation.svelte');
</script>

<script lang="ts">
	import { type ComponentProps } from 'svelte';
	import DeferredComponent from '#lib/components/DeferredComponent.svelte';
	import * as m from '#lib/paraglide/messages.js';
	import { Skeleton } from '#lib/components/ui/skeleton/index.js';
	import type GraduatedLegendImplementation from './GraduatedLegendImplementation.svelte';

	type Props = ComponentProps<typeof GraduatedLegendImplementation>;
	let props: Props = $props();
</script>

<DeferredComponent load={loadLegend} {props} failureTitle={m.legend_load_failed()}>
	{#snippet pending()}<Skeleton class="h-16 w-full rounded-md" />{/snippet}
</DeferredComponent>
