<script lang="ts">
	// The hover overlay for any map: mount it inside <BaseMap> with the map's
	// hover-interactive layers, keyed by MapLibre layer id, and it highlights the
	// feature under the pointer and shows that layer's tooltip, if it has one.
	//
	//   <BaseMap …>
	//     <GeoJSONSource id="stops" data={…} promoteId="id">
	//       <CircleLayer id="stops:circle" paint={circlePaint(…)} />
	//     </GeoJSONSource>
	//     <MapHover layers={new Map([['stops:circle', { tooltip: CATALOG_BY_SLUG.pt_stop.tooltip }]])} />
	//   </BaseMap>
	//
	// The highlight needs the source's `promoteId` (a stable feature id) and paint
	// built with `hoverCase()` (`layers/paint.ts`); the map must be interactive.
	// Precedence is draw order: the topmost layer drawn under the pointer answers.
	import { FeatureState, getMapContext, Popup } from 'svelte-maplibre-gl';

	import { createFeatureHover, type HoverLayer } from './featureHover.svelte';
	import FeatureTooltip from './FeatureTooltip.svelte';

	let { layers }: { layers: ReadonlyMap<string, HoverLayer> } = $props();

	const mapContext = getMapContext();
	const hover = createFeatureHover(() => mapContext.map ?? undefined, { layers: () => layers });
</script>

{#if hover.current}
	{@const hovered = hover.current}
	<!-- Highlight the hovered feature via feature-state, keyed so the prior one
		 clears on change. Only features with a stable id can be highlighted. -->
	{#if hovered.id != null}
		{#key `${hovered.source}:${hovered.id}`}
			<FeatureState
				source={hovered.source}
				sourceLayer={hovered.sourceLayer}
				id={hovered.id}
				state={{ hover: true }}
			/>
		{/key}
	{/if}
	{#if hovered.layer.tooltip}
		<Popup
			lnglat={hovered.lngLat}
			closeButton={false}
			closeOnClick={false}
			offset={12}
			class="ghsci-tooltip-popup"
		>
			<FeatureTooltip
				descriptor={hovered.layer.tooltip}
				properties={hovered.properties}
				aggregate={hovered.aggregate}
			/>
		</Popup>
	{/if}
{/if}

<style>
	/* The hover tooltip must not eat pointer events, or moving onto it fires the
	   map's mouseout and the tooltip flickers. */
	:global(.ghsci-tooltip-popup) {
		pointer-events: none;
	}

	/* Neutralize MapLibre's default popup chrome. The tooltip card owns its theme,
	   border, and shadow (from the app's tokens) so it stays readable on either canvas. */
	:global(.ghsci-tooltip-popup .maplibregl-popup-content) {
		background: transparent;
		padding: 0;
		border-radius: 0;
		box-shadow: none;
	}

	:global(.ghsci-tooltip-popup .maplibregl-popup-tip) {
		display: none;
	}
</style>
