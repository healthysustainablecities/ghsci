<script lang="ts">
	// Floating layer toggle panel. Each row binds its layer's `visible` flag (the
	// parent owns the $state array, so toggling here drives the map directly).
	//
	// One row shape, whatever the layer is:
	//
	//   [visibility] [legend symbol] [name] [count] [⋯ styling]
	//
	// The symbol is a LEGEND, not a control — drawn as the geometry the layer paints
	// (see LayerSymbol), including a colour ramp for graduated layers. Editing lives
	// behind the trailing ⋯ (see LayerStyleMenu). Both of those replace an inline
	// colour swatch that sat beside the checkbox as a second identical square, and a
	// reset button that appeared mid-row and shoved the count sideways.
	import type { LayerManifestEntry } from '#lib/api/layers.js';
	import { prefsStore } from '#lib/stores/preferences.svelte.js';
	import { CATALOG_BY_SLUG, resolveLayerStyle } from './layerCatalog';
	import { paletteRamp } from './palettes';
	import LayerSymbol from './LayerSymbol.svelte';
	import LayerStyleMenu from './LayerStyleMenu.svelte';
	import RasterLegend from './RasterLegend.svelte';
	import { coveredBy, nextShown } from './surfaces';
	import * as m from '#lib/paraglide/messages.js';
	import { Checkbox } from '#lib/components/ui/checkbox/index.js';
	import { formatNumber } from '#lib/utils.js';
	import { poiCategoryColor } from './poiCategories';

	type VisibleLayer = LayerManifestEntry & {
		visible: boolean;
		shownAt?: number;
		hiddenCategories?: string[];
	};

	// `floating` is gone: the Explore route that floated this over its own map is
	// now an 18-line redirect, so the docked rail is the only caller. The dark
	// skin it carried (white text, white accents) was applied REGARDLESS of the
	// flag, which rendered white-on-light once docked — invisible only because the
	// app defaults to dark. Theme tokens now, one skin.
	let {
		layers,
		surfaceAbove = null
	}: {
		layers: VisibleLayer[];
		/** The result drawn over every input layer, by name, while it shows. */
		surfaceAbove?: string | null;
	} = $props();

	const prefs = $derived(prefsStore.prefs);

	function displayName(layer: VisibleLayer): string {
		return CATALOG_BY_SLUG[layer.type_slug]?.name ?? layer.name;
	}

	// Group by THEME: what a layer is about, not how it was made, so the year's NDVI
	// sits with the open spaces and the surface temperature under urban heat. The
	// order is the registry's (`LayerTheme`); a theme with no layer is not shown.
	// The boundary stays LAST and carries no heading: with one row under it, a
	// heading was two lines of chrome explaining one checkbox.
	const THEMES: readonly [LayerManifestEntry['theme'], (() => string) | null][] = [
		['population', m.map_layer_population],
		['streets', m.layer_theme_streets],
		['destinations', m.layer_theme_destinations],
		['green_space', m.settings_section_green_space],
		['urban_heat', m.urban_heat_label],
		['reference', null]
	];
	const groups = $derived(
		THEMES.map(([theme, label]) => ({
			theme,
			label: label?.() ?? null,
			items: layers.filter((l) => l.theme === theme)
		})).filter((g) => g.items.length > 0)
	);

	function toggleCategory(layer: VisibleLayer, id: string, on: boolean) {
		const others = (layer.hiddenCategories ?? []).filter((hidden) => hidden !== id);
		layer.hiddenCategories = on ? others : [...others, id];
	}

	/** What hides a surface that is on, in words; '' when it shows or is a line. */
	function coverNote(layer: VisibleLayer): string {
		const cover = coveredBy(layer, layers, surfaceAbove);
		if (!cover) return '';
		const name =
			'name' in cover ? cover.name : displayName(layers.find((l) => l.type_slug === cover.slug)!);
		return m.layer_covered_by({ name });
	}
</script>

<div class="min-w-0 space-y-2">
	{#each groups as group (group.theme)}
		{#if group.label}
			<h2 class="text-muted-foreground px-1 text-2xs font-semibold tracking-wide uppercase">
				{group.label}
			</h2>
		{/if}
		<ul class="space-y-1">
			{#each group.items as layer (layer.type_slug)}
				{@const style = resolveLayerStyle(layer.type_slug, layer.color, prefs)}
				{@const label = displayName(layer)}
				{@const raster = layer.transport === 'raster'}
				{@const cover = coverNote(layer)}
				{@const renderAs = CATALOG_BY_SLUG[layer.type_slug]?.renderAs ?? 'circle'}
				<li
					class="group hover:bg-accent focus-within:bg-accent rounded-md px-1.5 py-1.5 text-sm transition-colors"
					data-testid={`layer-row-${layer.type_slug}`}
				>
					<div class="flex items-center gap-3">
						<Checkbox
							bind:checked={layer.visible}
							onCheckedChange={(on) => {
								if (on) layer.shownAt = nextShown();
							}}
							aria-label={`Show ${label}`}
						/>
						<!-- Symbol and name are ONE unit — together they answer "what is this and
							 what does it look like on the map" — so they sit in a tight group, set
							 apart from the checkbox by the wider row gap. Every desktop GIS (QGIS,
							 ArcGIS Pro, Google Earth) pairs them the same way; splitting them across
							 the row makes the eye travel to reunite them, and worse as names grow. -->
						<span class="flex min-w-0 flex-1 items-center gap-2">
							<LayerSymbol
								{renderAs}
								color={style.color}
								opacity={style.opacity}
								size={style.size}
								ramp={raster ? paletteRamp(prefs.palette, prefs.classification.classes) : null}
							/>
							<span class="text-foreground min-w-0 truncate font-medium leading-5">{label}</span>
						</span>
						<!-- A raster is one picture: its count of features would say 1. -->
						<span class="text-muted-foreground shrink-0 font-mono text-xs tabular-nums">
							{raster || layer.categories ? '' : formatNumber(layer.count)}
						</span>
						<!-- Always rendered, only revealed on hover/focus: reserving the slot is what
							 keeps the count column from moving, and keeping it focusable is what keeps
							 styling reachable without a pointer. -->
						<LayerStyleMenu
							slug={layer.type_slug}
							{label}
							{renderAs}
							{style}
							choropleth={raster}
							overridden={!!prefs.layers[layer.type_slug]}
							class="opacity-0 transition-opacity group-focus-within:opacity-100 group-hover:opacity-100 data-[state=open]:opacity-100"
						/>
					</div>
					{#if layer.visible && layer.categories?.length}
						<!-- The categories this project's POIs fall in: untick one to hide it.
							 Swatch = the colour the map paints it; no counts. -->
						<ul
							class="mt-1 ml-7 space-y-1"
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
					{/if}
					{#if cover}
						<p
							class="text-muted-foreground mt-0.5 ml-7 text-xs"
							data-testid={`layer-cover-${layer.type_slug}`}
						>
							{cover}
						</p>
					{:else if raster && layer.visible && layer.raster_url}
						<RasterLegend {layer} url={layer.raster_url} {label} />
					{:else if raster && layer.visible}
						<p
							class="text-muted-foreground mt-0.5 ml-7 text-xs"
							data-testid={`layer-not-yet-${layer.type_slug}`}
						>
							{m.map_not_yet()}
						</p>
					{/if}
				</li>
			{/each}
		</ul>
	{/each}
</div>
