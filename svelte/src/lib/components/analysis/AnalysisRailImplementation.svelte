<script lang="ts">
	// Analysis rail implementation: renders the panel registry, and nothing about any panel.
	//
	// Persistent icon strip + docked panel — the arrangement desktop GIS (ArcGIS
	// Pro, QGIS) and web map tools (Felt, Kepler, Mapbox Studio) all settled on.
	// Three properties follow from it, and each one deletes chrome this rail used
	// to carry:
	//
	//   · the highlighted icon IS the panel title, so there is no title row;
	//   · clicking the ACTIVE icon collapses, so there is no collapse button;
	//   · the strip never moves, so open and closed are ONE layout, not two.
	//
	// ONE component, TWO layouts, switched by CSS alone at `sm:` — the house
	// breakpoint, the one AppTopBar already switches on. No `matchMedia`, no second
	// component tree: bits-ui ships no drawer primitive and a JS breakpoint would
	// buy duplicated markup and a hydration seam for nothing.
	//
	//   ≥ sm   icon column (48px) │ + panel column (320px) when open
	//   < sm   icon row           │ + sheet below it when open
	//
	// Bottom rather than top on phones: this is a map-first view, and a bottom
	// sheet is what map apps converge on because it stays in thumb reach and
	// covers the map's edge instead of its centre.
	import { cn } from '#lib/utils.js';
	import { analysisPanelRegistry } from '#lib/analysis/panels.js';
	import { analysisPanels } from '#lib/stores/analysisPanels.svelte.js';
	import type { AnalysisWorkspace } from '#lib/analysis/workspace.js';
	import IndicatorsSelector from '#lib/components/analysis/IndicatorsSelector.svelte';
	import * as Toolbar from '#lib/components/ui/toolbar/index.js';
	import { Progress } from '#lib/components/ui/progress/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { conditionTextClass } from '#lib/components/ui/status-pill/index.js';
	import { TOUR_ANCHORS } from '#lib/onboarding/tourAnchors.js';

	let { workspace }: { workspace: AnalysisWorkspace } = $props();

	// A toolbar of disclosure buttons, not tabs: each tool shows or hides the one
	// panel beside the strip, and choosing the open tool again closes it, which a
	// tab never does. The toolbar gives the strip one tab stop and arrow keys.
	const uid = $props.id();
	const panelId = `${uid}-panel`;
	const toolId = (id: string) => `${uid}-tool-${id}`;

	const open = $derived(analysisPanels.railOpen);
	const panels = $derived(analysisPanelRegistry.filter((panel) => panel.isAvailable(workspace)));
	const activePanel = $derived(
		panels.find((panel) => panel.id === analysisPanels.activePanelId) ?? panels[0] ?? null
	);
	$effect(() => {
		if (panels.length && !panels.some((panel) => panel.id === analysisPanels.activePanelId)) {
			analysisPanels.setActivePanel(panels[0].id);
		}
	});

	// The tab IS the toggle: re-clicking the open tool closes the panel, any other
	// tool switches to it and opens. `reveal` writes both fields at once so the
	// two can never half-apply.
	function selectTool(id: string): void {
		if (open && id === analysisPanels.activePanelId) analysisPanels.setRailOpen(false);
		else analysisPanels.reveal(id);
	}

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

{#if panels.length}
	<aside
		aria-label="Analysis panel"
		data-tour={TOUR_ANCHORS.rail}
		data-open={open}
		class={cn(
			// A surface, not the canvas. On `bg-background` the rail was the same colour
			// as the page behind it, so the rows inside it hovered against a different
			// ground than rows anywhere else in the app and read as a weaker highlight.
			'bg-card flex w-full shrink-0 flex-col overflow-hidden border-t',
			'sm:h-auto sm:w-auto sm:flex-row sm:border-t-0 sm:border-r',
			open && 'h-[55vh] sm:h-auto'
		)}
	>
		<!-- The permanent tool strip. Present in every state, which is what makes the
		 collapsed and expanded rails the same layout rather than two. -->
		<Toolbar.Root
			orientation="vertical"
			aria-label="Analysis tools"
			class="flex shrink-0 flex-row justify-center gap-1 border-b p-1.5 sm:w-12 sm:flex-col sm:justify-start sm:border-b-0 sm:border-r"
		>
			{#each panels as panel (panel.id)}
				{@const Icon = panel.icon}
				{@const selected = open && panel.id === activePanel?.id}
				<!-- A CSS hover/focus label rather than <Tooltip>: bits-ui's Trigger renders
				 its OWN button, so wrapping these would nest interactive elements and give
				 every tab a second, unlabelled control in the accessibility tree.
				 It appears ONLY while collapsed. Anchored beside a 48px strip it lands on
				 whatever is next to it — with the panel open that is the panel, so hovering
				 the rail hid the content the user was reading. Collapsed, the icons are the
				 only affordance and the label floats harmlessly over the map. Open, the
				 panel beside them is the label, and `title` covers the other two icons
				 without a box of our own. -->
				<div class="group relative">
					<Toolbar.Button
						id={toolId(panel.id)}
						aria-expanded={selected}
						aria-controls={open ? panelId : undefined}
						aria-label={panel.label}
						aria-describedby={open ? undefined : `${uid}-hint-${panel.id}`}
						title={open ? panel.label : undefined}
						onclick={() => selectTool(panel.id)}
						data-testid={`rail-icon-${panel.id}`}
						class={cn(
							'focus-visible:ring-ring flex items-center justify-center rounded-md p-2 focus-visible:ring-2 focus-visible:outline-none',
							// Selected uses the SAME token as hover, not the quieter `muted`:
							// `muted` is the passive fill, so a selected tool was rendering
							// weaker than a merely hovered one.
							selected
								? 'bg-accent text-accent-foreground'
								: 'text-muted-foreground hover:bg-accent hover:text-accent-foreground'
						)}
					>
						<Icon class="size-4" />
					</Toolbar.Button>
					{#if !open}
						<span
							id={`${uid}-hint-${panel.id}`}
							role="tooltip"
							class="bg-popover text-popover-foreground pointer-events-none absolute top-full left-1/2 z-50 mt-1.5 -translate-x-1/2 rounded-md border px-2 py-1 text-xs whitespace-nowrap opacity-0 shadow-md transition-opacity group-focus-within:opacity-100 group-hover:opacity-100 sm:top-1/2 sm:left-full sm:mt-0 sm:ml-1.5 sm:-translate-x-0 sm:-translate-y-1/2"
						>
							{panel.label}
						</span>
					{/if}
				</div>
			{/each}
		</Toolbar.Root>

		{#if open && activePanel}
			{@const ActivePanel = activePanel.component}
			<div class="flex min-h-0 w-full flex-1 flex-col sm:w-80 sm:flex-none">
				{#if workspace.indicatorProgress}
					{@const progress = workspace.indicatorProgress}
					<!-- The input layers above are this run's and stay usable; indicator
						 results publish together when the set is complete, so this says how
						 far that has got rather than blanking the rail until then. No live
						 region: the workflow bar already announces the phase. -->
					<div class="shrink-0 space-y-1.5 border-b p-3">
						<div class="flex items-center gap-2 text-sm">
							<Spinner class={`size-3.5 ${conditionTextClass('busy')}`} aria-hidden="true" />
							<span class="font-medium">Computing indicators</span>
							<span class="text-muted-foreground ml-auto text-xs tabular-nums">
								{progress.done} of {progress.total}
							</span>
						</div>
						<Progress
							value={(progress.done / progress.total) * 100}
							class="h-1"
							aria-label="Indicators computed"
						/>
						<p class="text-muted-foreground text-[11px]">
							{workspace.metrics.length
								? 'Showing the last published results until all are computed.'
								: 'Results appear when all are computed.'}
						</p>
					</div>
				{/if}
				{#if workspace.metrics.length}
					<div class="min-w-0 shrink-0 border-b p-3">
						<IndicatorsSelector {workspace} />
					</div>
				{/if}
				<div
					id={panelId}
					class="min-w-0 flex-1 overflow-y-auto p-3"
					role="region"
					aria-labelledby={toolId(activePanel.id)}
					data-tour={TOUR_ANCHORS.panel}
				>
					<ActivePanel {workspace} />
				</div>
			</div>
		{/if}
	</aside>
{/if}
