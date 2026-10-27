<script lang="ts">
	// The painted layer's features on screen, as a table: what a pointer reads off
	// the map one cell at a time, for the keyboard and a screen reader at once. The
	// button reads the map; the sheet (`MapDataSheet`) is loaded on the first open,
	// as the run sheet is.
	import { Table2 } from '@lucide/svelte';
	import DeferredComponent from '#lib/components/DeferredComponent.svelte';
	import * as m from '#lib/paraglide/messages.js';
	import type { ViewSnapshot } from './viewRows';

	let {
		read,
		unit = '',
		triggerClass = ''
	}: {
		/** The features on screen now, and whether they are overview areas. */
		read: () => ViewSnapshot;
		/** The values' unit, said once above the table. */
		unit?: string;
		/** The button's look: the host's own icon buttons'. */
		triggerClass?: string;
	} = $props();

	let view = $state.raw<ViewSnapshot | null>(null);
</script>

<button
	type="button"
	class={triggerClass}
	aria-haspopup="dialog"
	aria-expanded={!!view}
	aria-label={m.map_data_open()}
	title={m.map_data_open()}
	onclick={() => (view = read())}
>
	<Table2 class="size-3.5" />
</button>

{#if view}
	<DeferredComponent
		load={() => import('./MapDataSheet.svelte')}
		failureTitle="The data table failed to load"
		props={{ view, unit, onClose: () => (view = null) }}
	>
		{#snippet pending()}{/snippet}
	</DeferredComponent>
{/if}
