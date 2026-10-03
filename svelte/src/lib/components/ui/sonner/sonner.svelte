<script lang="ts">
	import { type ComponentProps } from 'svelte';
	import DeferredComponent from '#lib/components/DeferredComponent.svelte';
	import type SonnerImplementation from './SonnerImplementation.svelte';

	type Props = ComponentProps<typeof SonnerImplementation>;
	let props: Props = $props();
</script>

<DeferredComponent
	load={() => import('./SonnerImplementation.svelte')}
	{props}
	failureTitle="Notifications failed to load"
>
	{#snippet pending()}{/snippet}
</DeferredComponent>
