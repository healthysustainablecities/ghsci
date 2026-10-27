<script lang="ts">
	import { type ComponentProps } from 'svelte';
	import DeferredComponent from '#lib/components/DeferredComponent.svelte';
	import * as m from '#lib/paraglide/messages.js';
	import { cn } from '#lib/utils.js';
	import type ProjectCreateFormImplementation from './ProjectCreateFormImplementation.svelte';

	// The create form loads on demand: its place search (a command palette and the
	// geocoder client) is most of the projects page's weight, and most visits to the
	// page open a project rather than create one. The placeholder holds the form's
	// height, so its arrival does not move the page.
	type Props = ComponentProps<typeof ProjectCreateFormImplementation>;
	let props: Props = $props();
</script>

<DeferredComponent
	load={() => import('./ProjectCreateFormImplementation.svelte')}
	{props}
	failureTitle={m.create_form_failed()}
>
	{#snippet pending()}
		<div
			aria-busy="true"
			class={cn(
				props.chrome === 'card'
					? 'bg-card min-h-[23rem] rounded-2xl border shadow-sm'
					: 'min-h-[15.5rem]'
			)}
		></div>
	{/snippet}
</DeferredComponent>
