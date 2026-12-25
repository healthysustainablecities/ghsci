<script lang="ts" module>
	const loadIndicators = () => import('#lib/components/analysis/panels/IndicatorsPanel.svelte');
	/** The indicators, or one of the panel's drill-ins. */
	export type SideView = 'indicators' | 'downloads' | 'areas';
</script>

<script lang="ts">
	// The Analysis side panel (a sheet on a phone): the indicator list, with the user's
	// areas and the downloads a step in from its foot. Each view loads when shown.
	import { ArrowLeft, Download, Shapes } from '@lucide/svelte';
	import { tick, type ComponentProps } from 'svelte';
	import type { AreasController } from '#lib/analysis/areasController.svelte.js';
	import type { AnalysisWorkspace } from '#lib/analysis/workspace.js';
	import DeferredComponent from '#lib/components/DeferredComponent.svelte';
	import { buttonVariants } from '#lib/components/ui/button/index.js';
	import * as msg from '#lib/paraglide/messages.js';
	import { cn } from '#lib/utils.js';
	import type IndicatorsPanel from './panels/IndicatorsPanel.svelte';

	let {
		view = $bindable(),
		element = $bindable(),
		workspace,
		areas,
		marks,
		muted
	}: {
		view: SideView;
		/** What holds the panel, for the page to know the reader is in it. */
		element?: HTMLElement;
		workspace: AnalysisWorkspace;
		areas: AreasController;
	} & Pick<ComponentProps<typeof IndicatorsPanel>, 'marks' | 'muted'> = $props();

	let backButton = $state<HTMLElement>();
	const openers = $state<{ downloads?: HTMLElement; areas?: HTMLElement }>({});
	/** The reader's own moves take the focus along: to the way back, and back to where
	 *  they came from. */
	async function openView(next: Exclude<SideView, 'indicators'>) {
		view = next;
		await tick();
		backButton?.focus();
	}
	async function backToList() {
		const from = view;
		view = 'indicators';
		await tick();
		if (from !== 'indicators') openers[from]?.focus();
	}
	const hasDownloads = $derived(
		workspace.metrics.length > 0 ||
			workspace.layers.length > 0 ||
			workspace.reports.items.length > 0
	);
</script>

<div class="contents" bind:this={element}>
	{#if view === 'indicators'}
		<div class="min-h-0 flex-1 overflow-y-auto p-3">
			<DeferredComponent
				load={loadIndicators}
				props={{ workspace, marks, muted }}
				failureTitle={msg.indicator_list_load_failed()}
				loadingMessage={msg.indicators_loading()}
			/>
		</div>
		<div class="border-t p-2">
			{#if areas.rows.length}
				<button
					type="button"
					bind:this={openers.areas}
					onclick={() => openView('areas')}
					class={cn(buttonVariants({ variant: 'ghost' }), 'w-full justify-start')}
				>
					<Shapes class="size-4" aria-hidden="true" />
					{msg.analysis_tool_areas()}
				</button>
			{/if}
			{#if hasDownloads}
				<button
					type="button"
					bind:this={openers.downloads}
					onclick={() => openView('downloads')}
					class={cn(buttonVariants({ variant: 'ghost' }), 'w-full justify-start')}
				>
					<Download class="size-4" aria-hidden="true" />
					{msg.downloads_label()}
				</button>
			{/if}
		</div>
	{:else}
		<div class="flex items-center gap-1 border-b px-2 py-1.5">
			<button
				type="button"
				bind:this={backButton}
				onclick={backToList}
				class={cn(buttonVariants({ variant: 'ghost', size: 'sm' }), 'gap-1.5')}
			>
				<ArrowLeft class="size-4" aria-hidden="true" />
				{msg.indicator_list_label()}
			</button>
			<h2 class="ml-auto pr-2 text-sm font-medium">
				{view === 'areas' ? msg.analysis_tool_areas() : msg.downloads_label()}
			</h2>
		</div>
		<div class="flex min-h-0 flex-1 flex-col overflow-y-auto p-3">
			{#if view === 'areas'}
				<DeferredComponent
					load={() => import('#lib/components/analysis/panels/AreasPanel.svelte')}
					props={{ areas }}
					failureTitle={msg.areas_load_failed()}
					loadingMessage={msg.spinner_loading()}
				/>
			{:else}
				<DeferredComponent
					load={() => import('#lib/components/analysis/panels/GroupedDownloads.svelte')}
					props={{ workspace }}
					failureTitle={msg.downloads_load_failed()}
					loadingMessage={msg.spinner_loading()}
				/>
			{/if}
		</div>
	{/if}
</div>
