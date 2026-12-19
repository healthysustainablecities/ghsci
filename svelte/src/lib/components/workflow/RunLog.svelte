<script lang="ts">
	// The run log loads when it is first opened: most visits to Analysis never
	// open it, and it carries the phase inspector.
	import { type ComponentProps } from 'svelte';
	import DeferredComponent from '#lib/components/DeferredComponent.svelte';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import type RunLogImplementation from './RunLogImplementation.svelte';

	type Props = ComponentProps<typeof RunLogImplementation>;
	let props: Props = $props();
</script>

<DeferredComponent
	load={() => import('./RunLogImplementation.svelte')}
	{props}
	failureTitle="Run log failed to load"
>
	{#snippet pending()}
		<section
			class="bg-background absolute inset-0 z-40 flex min-h-0 flex-col"
			aria-label={m.run_log_title()}
		>
			<LoadingState message={m.spinner_loading()} />
		</section>
	{/snippet}
</DeferredComponent>
