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
	import { Checkbox } from '#lib/components/ui/checkbox/index.js';
	import { formatNumber } from '#lib/utils.js';

	type VisibleLayer = LayerManifestEntry & { visible: boolean };

	// `floating` is gone: the Explore route that floated this over its own map is
	// now an 18-line redirect, so the docked rail is the only caller. The dark
	// skin it carried (white text, white accents) was applied REGARDLESS of the
	// flag, which rendered white-on-light once docked — invisible only because the
	// app defaults to dark. Theme tokens now, one skin.
	let { layers }: { layers: VisibleLayer[] } = $props();

	const prefs = $derived(prefsStore.prefs);

	function displayName(layer: VisibleLayer): string {
		return CATALOG_BY_SLUG[layer.type_slug]?.name ?? layer.name;
	}

	// Group by ROLE, not by route. A user overlaying an input on an indicator
	// surface should not have to change page to do it, so the panel names what each
	// layer IS. Order is fixed (results read first); `z_index` still owns draw order.
	const ROLE_ORDER = ['result', 'input', 'reference'] as const;
	// Reference layers stay LAST but carry no heading: with one boundary row under
	// it, a "Reference / Boundaries and context." header was two lines of chrome
	// explaining one checkbox. Order alone separates them.
	//
	// The input heading is phrased as the action, matching "Select an indicator"
	// over the other panel's picker: the rail tooltip already names the panel, so a
	// second "Input layers" would only repeat it — what the bare checkbox list was
	// missing is that they are there to be turned on.
	const ROLE_LABELS: Partial<Record<(typeof ROLE_ORDER)[number], string>> = {
		result: 'Results',
		input: 'Select an input layer'
	};
	const groups = $derived(
		ROLE_ORDER.map((role) => ({
			role,
			label: ROLE_LABELS[role],
			items: layers.filter((l) => (l.role ?? 'input') === role)
		})).filter((g) => g.items.length > 0)
	);
</script>

<div class="min-w-0 space-y-2">
	{#each groups as group (group.role)}
		{#if group.label}
			<h2 class="text-muted-foreground px-1 text-[11px] font-semibold tracking-wide uppercase">
				{group.label}
			</h2>
		{/if}
		<ul class="space-y-1">
			{#each group.items as layer (layer.type_slug)}
				{@const style = resolveLayerStyle(layer.type_slug, layer.color, prefs)}
				{@const label = displayName(layer)}
				{@const choropleth = !!layer.choropleth_attribute}
				{@const renderAs = CATALOG_BY_SLUG[layer.type_slug]?.renderAs ?? 'circle'}
				<li
					class="group hover:bg-accent focus-within:bg-accent rounded-md px-1.5 py-1.5 text-sm transition-colors"
					data-testid={`layer-row-${layer.type_slug}`}
				>
					<div class="flex items-center gap-3">
						<Checkbox bind:checked={layer.visible} aria-label={`Show ${label}`} />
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
								ramp={choropleth ? paletteRamp(prefs.palette, prefs.classification.classes) : null}
							/>
							<span class="text-foreground min-w-0 truncate font-medium leading-5">{label}</span>
						</span>
						<span class="text-muted-foreground shrink-0 font-mono text-xs tabular-nums">
							{formatNumber(layer.count)}
						</span>
						<!-- Always rendered, only revealed on hover/focus: reserving the slot is what
							 keeps the count column from moving, and keeping it focusable is what keeps
							 styling reachable without a pointer. -->
						<LayerStyleMenu
							slug={layer.type_slug}
							{label}
							{renderAs}
							{style}
							{choropleth}
							overridden={!!prefs.layers[layer.type_slug]}
							class="opacity-0 transition-opacity group-focus-within:opacity-100 group-hover:opacity-100 data-[state=open]:opacity-100"
						/>
					</div>
				</li>
			{/each}
		</ul>
	{/each}
</div>
