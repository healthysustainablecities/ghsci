<script lang="ts">
	// The Analysis rail: renders the panel registry, and nothing about any panel.
	//
	// ONE component, TWO layouts, switched by CSS alone at `sm:` — the house
	// breakpoint, the one AppTopBar already switches on. No `matchMedia`, no second
	// component tree: bits-ui ships no drawer primitive and a JS breakpoint would
	// buy duplicated markup and a hydration seam for nothing.
	//
	//   ≥ sm   left column (320px) │ collapsed → 48px icon strip
	//   < sm   bottom sheet        │ collapsed → bottom bar of icons
	//
	// Bottom rather than top on phones: this is a map-first view, and a bottom
	// sheet is what map apps converge on because it stays in thumb reach and
	// covers the map's edge instead of its centre.
	import { PanelLeftClose, PanelLeftOpen } from '@lucide/svelte';
	import {
		Collapsible,
		CollapsibleContent,
		CollapsibleTrigger
	} from '$lib/components/ui/collapsible';
	import { Tooltip } from '$lib/components/ui/tooltip';
	import { analysisPanelRegistry } from '$lib/analysis/panels';
	import { analysisPanels } from '$lib/stores/analysisPanels.svelte';
	import type { AnalysisWorkspace } from '$lib/state/analysisWorkspace';

	let { workspace }: { workspace: AnalysisWorkspace } = $props();

	const open = $derived(analysisPanels.railOpen);

	// ⌘B / Ctrl+B, matching the app's one existing global shortcut
	// (MetricCombobox's ⌘K). Ignored while typing so it can't fight a search field.
	$effect(() => {
		function onKey(e: KeyboardEvent) {
			if (!(e.metaKey || e.ctrlKey) || e.key.toLowerCase() !== 'b') return;
			const el = e.target as HTMLElement | null;
			if (el && /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName)) return;
			e.preventDefault();
			analysisPanels.toggleRail();
		}
		window.addEventListener('keydown', onKey);
		return () => window.removeEventListener('keydown', onKey);
	});
</script>

<aside
	aria-label="Analysis panel"
	data-tour="analysis-rail"
	data-open={open}
	class="bg-background flex shrink-0 flex-col overflow-hidden {open
		? 'h-[55vh] w-full border-t sm:h-auto sm:w-80 sm:border-t-0 sm:border-r'
		: 'w-full border-t sm:h-auto sm:w-12 sm:border-t-0 sm:border-r'}"
>
	<!-- Header: the collapse toggle. On a phone the rail sits BELOW the map, so the
		 icon points the way it actually moves things on that axis only at sm+. -->
	<div
		class="flex shrink-0 items-center justify-between gap-1 px-2 py-1.5 {open
			? ''
			: 'sm:justify-center'}"
	>
		{#if open}
			<span
				class="text-muted-foreground truncate px-2 text-[11px] font-semibold tracking-wide uppercase"
			>
				Analysis
			</span>
		{/if}
		<Tooltip label={open ? 'Hide panel (⌘B)' : 'Show panel (⌘B)'} side="right">
			<button
				type="button"
				onclick={() => analysisPanels.toggleRail()}
				aria-expanded={open}
				aria-label={open ? 'Hide analysis panel' : 'Show analysis panel'}
				data-testid="rail-toggle"
				class="text-muted-foreground hover:text-foreground hover:bg-muted/60 focus-visible:ring-ring/50 rounded-md p-1.5 focus-visible:ring-2 focus-visible:outline-none"
			>
				{#if open}
					<PanelLeftClose class="size-4" />
				{:else}
					<PanelLeftOpen class="size-4" />
				{/if}
			</button>
		</Tooltip>
	</div>

	{#if open}
		<div class="min-w-0 flex-1 overflow-y-auto">
			{#each analysisPanelRegistry as panel (panel.id)}
				{@const Panel = panel.component}
				{@const panelOpen = analysisPanels.isOpen(panel.id, panel.defaultOpen)}
				<Collapsible
					open={panelOpen}
					onOpenChange={(v) => analysisPanels.setOpen(panel.id, v)}
					class="border-b"
				>
					<CollapsibleTrigger open={panelOpen}>{panel.label}</CollapsibleTrigger>
					<CollapsibleContent class="max-h-[34vh] overflow-y-auto px-3 pb-3">
						<Panel {workspace} />
					</CollapsibleContent>
				</Collapsible>
			{/each}
		</div>
	{:else}
		<!-- Collapsed: the registry's own icons. Tapping one expands the rail AND
			 opens that panel, so nothing is unreachable and a new entry gets its
			 affordance here for free. Row on a phone, column on a desktop. -->
		<div class="flex shrink-0 flex-row justify-center gap-1 px-2 pb-2 sm:flex-col sm:justify-start">
			{#each analysisPanelRegistry as panel (panel.id)}
				{@const Icon = panel.icon}
				<Tooltip label={panel.label} side="right">
					<button
						type="button"
						onclick={() => analysisPanels.reveal(panel.id)}
						aria-label={panel.label}
						data-testid={`rail-icon-${panel.id}`}
						class="text-muted-foreground hover:text-foreground hover:bg-muted/60 focus-visible:ring-ring/50 rounded-md p-2 focus-visible:ring-2 focus-visible:outline-none"
					>
						<Icon class="size-4" />
					</button>
				</Tooltip>
			{/each}
		</div>
	{/if}
</aside>
