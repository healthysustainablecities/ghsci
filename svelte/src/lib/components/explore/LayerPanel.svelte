<script lang="ts">
	// Floating layer toggle panel. Each row binds its layer's `visible` flag (the
	// parent owns the $state array, so toggling here drives the map directly).
	//
	// Two row kinds:
	//  • Flat-fill / line / circle layers expose an editable colour swatch — picking
	//    a colour writes a per-layer override to the preferences store (keyed by
	//    stable type_slug), which the map paints from immediately; the ↺ button
	//    (shown only when an override exists) reverts to the default. The swatch
	//    shows the layer's ON-MAP appearance (its colour at its opacity, over white)
	//    so it matches what's drawn.
	//  • Choropleth layers (e.g. grid cells by population) have no single colour, so
	//    they are represented by the layer name only; the graduated legend lives as
	//    a dedicated map overlay so the panel stays a compact visibility control.
	import { RotateCcw } from '@lucide/svelte';
	import type { LayerManifestEntry } from '$lib/api/layers';
	import { prefsStore } from '$lib/stores/preferences.svelte';
	import { CATALOG_BY_SLUG, resolveLayerStyle } from './layerCatalog';
	import PaletteMenu from './PaletteMenu.svelte';

	type VisibleLayer = LayerManifestEntry & { visible: boolean };

	let {
		layers,
		floating = true
	}: {
		layers: VisibleLayer[];
		/** Explore floats this over its map; the Analysis workspace docks it in the
		 *  left rail, where it must not be absolutely positioned or dark-on-light. */
		floating?: boolean;
	} = $props();

	const prefs = $derived(prefsStore.prefs);

	function displayName(layer: VisibleLayer): string {
		return CATALOG_BY_SLUG[layer.type_slug]?.name ?? layer.name;
	}

	// Group by ROLE, not by route. A user overlaying an input on an indicator
	// surface should not have to change page to do it, so the panel names what each
	// layer IS. Order is fixed (results read first); `z_index` still owns draw order.
	const ROLE_ORDER = ['result', 'input', 'reference'] as const;
	const ROLE_LABELS: Record<string, string> = {
		result: 'Results',
		input: 'Inputs',
		reference: 'Reference'
	};
	// Inputs are ingested across the ACQUISITION BUFFER — a ring beyond the analysis
	// region that exists so edge effects (a park or shop just outside the boundary
	// still being reachable) don't bias the results. Indicator surfaces are scoped to
	// the analysis region itself. So an input layer visibly extends past the
	// choropleth, which reads as a bug unless the panel says why.
	const ROLE_HINTS: Record<string, string> = {
		input: 'Ingested across the acquisition buffer, so they extend beyond the analysis region.',
		reference: 'Boundaries and context.'
	};
	const groups = $derived(
		ROLE_ORDER.map((role) => ({
			role,
			label: ROLE_LABELS[role],
			items: layers.filter((l) => (l.role ?? 'input') === role)
		})).filter((g) => g.items.length > 0)
	);
</script>

<div
	class={floating
		? 'absolute top-16 right-3 left-3 z-10 max-h-[42vh] w-auto space-y-2 overflow-y-auto rounded-lg border border-white/15 bg-zinc-950/88 p-3 text-white shadow-xl shadow-black/25 backdrop-blur sm:top-4 sm:right-4 sm:left-auto sm:max-h-[calc(100vh-2rem)] sm:w-72'
		: 'space-y-2 text-inherit'}
>
	{#if floating}
		<h2 class="px-1 text-[11px] font-semibold tracking-wide text-white/55 uppercase">Layers</h2>
	{/if}
	{#each groups as group (group.role)}
		<h3
			class={floating
				? 'px-1 text-[11px] font-semibold tracking-wide text-white/55 uppercase'
				: 'text-muted-foreground px-1 text-[11px] font-semibold tracking-wide uppercase'}
		>
			{group.label}
		</h3>
		{#if ROLE_HINTS[group.role]}
			<p
				class={floating
					? 'px-1 text-[11px] text-white/45'
					: 'text-muted-foreground/80 px-1 text-[11px]'}
			>
				{ROLE_HINTS[group.role]}
			</p>
		{/if}
		<ul class="space-y-1">
			{#each group.items as layer (layer.type_slug)}
				{@const style = resolveLayerStyle(layer.type_slug, layer.color, prefs)}
				{@const label = displayName(layer)}
				<li
					class="rounded-md px-1.5 py-1.5 text-sm transition-colors hover:bg-white/8 focus-within:bg-white/8"
					data-testid={`layer-row-${layer.type_slug}`}
				>
					<div class="flex items-center gap-2">
						<input
							type="checkbox"
							bind:checked={layer.visible}
							class="size-3.5 accent-white"
							aria-label={`Show ${label}`}
						/>
						{#if layer.choropleth_attribute}
							<PaletteMenu label={`Change ${label} palette`} />
						{:else}
							<!-- Chip = colour at the layer's opacity over white (matches the map over
							the light basemap); the invisible native picker fills it for editing. -->
							<label
								class="relative inline-block size-4 shrink-0 cursor-pointer overflow-hidden rounded-sm border border-white/45 bg-white"
								title={`Color for ${label}`}
							>
								<span
									class="absolute inset-0"
									style={`background-color:${style.color};opacity:${style.opacity}`}
								></span>
								<input
									type="color"
									value={style.color}
									aria-label={`Color for ${label}`}
									class="absolute inset-0 cursor-pointer opacity-0"
									oninput={(e) =>
										prefsStore.setLayerStyle(layer.type_slug, { color: e.currentTarget.value })}
								/>
							</label>
						{/if}
						<span class="min-w-0 flex-1">
							<span class="block truncate font-medium leading-5 text-white/92">{label}</span>
						</span>
						{#if !layer.choropleth_attribute && prefs.layers[layer.type_slug]?.color}
							<button
								type="button"
								class="shrink-0 text-white/50 hover:text-white"
								title="Reset to default color"
								aria-label={`Reset ${label} color`}
								onclick={() => prefsStore.clearLayerStyle(layer.type_slug, 'color')}
							>
								<RotateCcw class="size-3.5" />
							</button>
						{/if}
						<span class="shrink-0 font-mono text-xs text-white/50 tabular-nums">
							{layer.count.toLocaleString()}
						</span>
					</div>
				</li>
			{/each}
		</ul>
	{/each}
</div>
