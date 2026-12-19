<script lang="ts">
	// The map layers on the shared grouped list — the same search, chips,
	// headings and keyboard as the indicators and the downloads. Each row keeps
	// what the old floating panel's row had: tick to show, the legend symbol, the name, the
	// count, the ⋯ style menu, and below it the POI categories, the "covered by"
	// note or the raster's legend. Choosing a row (click, Enter) shows or hides it.
	import type { LayerManifestEntry } from '#lib/api/layers.js';
	import { prefsStore } from '#lib/stores/preferences.svelte.js';
	import { CATALOG_BY_SLUG, resolveLayerStyle } from './layerCatalog';
	import { paletteRamp } from './palettes';
	import LayerSymbol from './LayerSymbol.svelte';
	import LayerStyleMenu from './LayerStyleMenu.svelte';
	import RasterLegend from './RasterLegend.svelte';
	import { coveredBy, nextShown } from './surfaces';
	import { poiCategoryColor } from './poiCategories';
	import * as m from '#lib/paraglide/messages.js';
	import { Checkbox } from '#lib/components/ui/checkbox/index.js';
	import GroupedList, { type ListGroup } from '#lib/components/ui/grouped-list/GroupedList.svelte';
	import type { AnalysisWorkspace } from '#lib/analysis/workspace.js';
	import { formatNumber } from '#lib/utils.js';

	type VisibleLayer = LayerManifestEntry & {
		visible: boolean;
		shownAt?: number;
		hiddenCategories?: string[];
	};

	// The Analysis rail mounts panels with `{ workspace }`; `layers` + `surfaceAbove`
	// are what it reads from it. ponytail: drop `workspace` when the panel registry goes.
	let {
		layers: layersProp,
		surfaceAbove: surfaceProp = null,
		workspace
	}: {
		layers?: VisibleLayer[];
		surfaceAbove?: string | null;
		workspace?: AnalysisWorkspace;
	} = $props();
	const layers = $derived(layersProp ?? workspace?.layers ?? []);
	const surfaceAbove = $derived(workspace ? workspace.surfaceAbove : surfaceProp);

	const prefs = $derived(prefsStore.prefs);
	const displayName = (layer: VisibleLayer) => CATALOG_BY_SLUG[layer.type_slug]?.name ?? layer.name;

	const THEMES: readonly [LayerManifestEntry['theme'], () => string][] = [
		['population', m.map_layer_population],
		['streets', m.layer_theme_streets],
		['destinations', m.layer_theme_destinations],
		['green_space', m.settings_section_green_space],
		['urban_heat', m.urban_heat_label],
		['reference', m.layer_theme_reference]
	];
	const groups = $derived<ListGroup<VisibleLayer>[]>(
		THEMES.map(([theme, label]) => ({
			key: theme,
			label: label(),
			items: layers.filter((l) => l.theme === theme)
		})).filter((g) => g.items.length > 0)
	);

	function toggle(layer: VisibleLayer) {
		layer.visible = !layer.visible;
		if (layer.visible) layer.shownAt = nextShown();
	}

	function toggleCategory(layer: VisibleLayer, id: string, on: boolean) {
		const others = (layer.hiddenCategories ?? []).filter((hidden) => hidden !== id);
		layer.hiddenCategories = on ? others : [...others, id];
	}

	function coverNote(layer: VisibleLayer): string {
		const cover = coveredBy(layer, layers, surfaceAbove);
		if (!cover) return '';
		const name =
			'name' in cover ? cover.name : displayName(layers.find((l) => l.type_slug === cover.slug)!);
		return m.layer_covered_by({ name });
	}

	// Controls inside a row act on themselves, not on the row.
	const own = (event: Event) => event.stopPropagation();
</script>

<GroupedList
	class="max-h-[65vh]"
	label={m.layers_label()}
	placeholder={m.layers_search()}
	{groups}
	itemKey={(layer) => layer.type_slug}
	keywords={(layer) => [displayName(layer), layer.type_slug]}
	onSelect={toggle}
	checked={(layer) => layer.visible}
>
	{#snippet row(layer)}
		{@const style = resolveLayerStyle(layer.type_slug, layer.color, prefs)}
		{@const label = displayName(layer)}
		{@const raster = layer.transport === 'raster'}
		{@const cover = coverNote(layer)}
		{@const renderAs = CATALOG_BY_SLUG[layer.type_slug]?.renderAs ?? 'circle'}
		<div class="group flex min-w-0 flex-1 flex-col" data-testid={`layer-row-${layer.type_slug}`}>
			<div class="flex items-center gap-3">
				<Checkbox
					checked={layer.visible}
					tabindex={-1}
					aria-hidden="true"
					class="pointer-events-none"
				/>
				<span class="flex min-w-0 flex-1 items-center gap-2">
					<LayerSymbol
						{renderAs}
						color={style.color}
						opacity={style.opacity}
						size={style.size}
						ramp={raster ? paletteRamp(prefs.palette, prefs.classification.classes) : null}
					/>
					<span class="min-w-0 truncate">{label}</span>
				</span>
				<span class="text-muted-foreground shrink-0 text-xs tabular-nums">
					{raster || layer.categories ? '' : formatNumber(layer.count)}
				</span>
				<span role="presentation" onclick={own} onkeydown={own}>
					<LayerStyleMenu
						slug={layer.type_slug}
						{label}
						{renderAs}
						{style}
						choropleth={raster}
						overridden={!!prefs.layers[layer.type_slug]}
						class="transition-opacity sm:opacity-0 sm:group-focus-within:opacity-100 sm:group-hover:opacity-100 sm:data-[state=open]:opacity-100"
					/>
				</span>
			</div>
			{#if cover}
				<p
					class="text-muted-foreground mt-0.5 ml-7 text-xs"
					data-testid={`layer-cover-${layer.type_slug}`}
				>
					{cover}
				</p>
			{:else if raster && layer.visible && !layer.raster_url}
				<p
					class="text-muted-foreground mt-0.5 ml-7 text-xs"
					data-testid={`layer-not-yet-${layer.type_slug}`}
				>
					{m.map_not_yet()}
				</p>
			{/if}
		</div>
	{/snippet}
	{#snippet detail(layer)}
		{@const label = displayName(layer)}
		{#if layer.visible && layer.categories?.length}
			<ul
				class="mt-1 mb-1 ml-10 space-y-1 px-2"
				aria-label={m.map_poi_categories()}
				data-testid={`layer-categories-${layer.type_slug}`}
			>
				{#each layer.categories as category (category.id)}
					<li class="flex items-center gap-2 text-xs">
						<Checkbox
							checked={!layer.hiddenCategories?.includes(category.id)}
							onCheckedChange={(on) => toggleCategory(layer, category.id, !!on)}
							aria-label={m.map_poi_category_show({ label: category.label })}
						/>
						<span
							class="size-2.5 shrink-0 rounded-full"
							style:background-color={poiCategoryColor(layer.categories, category.id)}
							aria-hidden="true"
						></span>
						<span class="min-w-0 truncate">{category.label}</span>
					</li>
				{/each}
			</ul>
		{:else if layer.transport === 'raster' && layer.visible && layer.raster_url && !coverNote(layer)}
			<div class="mb-1 ml-10 px-2"><RasterLegend {layer} url={layer.raster_url} {label} /></div>
		{/if}
	{/snippet}
</GroupedList>
