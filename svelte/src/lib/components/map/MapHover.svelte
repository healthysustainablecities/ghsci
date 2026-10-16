<script lang="ts">
	// The hover overlay for any map: mount it inside <BaseMap> with the map's
	// hover-interactive layers, keyed by MapLibre layer id, and it highlights the
	// feature under the pointer and shows that layer's tooltip, if it has one. A
	// click or tap pins the card (touch has no hover); its close button, Escape, or
	// a click on nothing inspectable closes it, and a screen reader hears it.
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
	import { getMapContext, Popup } from 'svelte-maplibre-gl';

	import * as m from '#lib/paraglide/messages.js';
	import {
		createFeatureHover,
		sameFeature,
		type HoveredFeature,
		type HoverLayer
	} from './featureHover.svelte';
	import FeatureTooltip from './FeatureTooltip.svelte';
	import { tooltipRows, tooltipTitle } from './tooltip';

	let { layers }: { layers: ReadonlyMap<string, HoverLayer> } = $props();

	const mapContext = getMapContext();
	const hover = createFeatureHover(() => mapContext.map ?? undefined, { layers: () => layers });

	// A hit whose layer has a tooltip is a card.
	const card = (f: HoveredFeature | null) =>
		f?.layer.tooltip ? { ...f, tooltip: f.layer.tooltip } : null;
	// No hover card on the pinned feature: a tap is a move and a click, and the pinned
	// card already says it.
	const hoverCard = $derived(sameFeature(hover.current, hover.pinned) ? null : card(hover.current));
	const pinCard = $derived(card(hover.pinned));

	// What a screen reader hears when a card is pinned: the card's text in reading order.
	const pinnedText = $derived(
		pinCard
			? [
					tooltipTitle(pinCard.tooltip, pinCard.properties),
					pinCard.aggregate ? m.map_tooltip_area_average() : '',
					...tooltipRows(pinCard.tooltip, pinCard.properties).map(
						(row) => `${row.label}: ${row.value}`
					)
				]
					.filter(Boolean)
					.join('. ')
			: ''
	);

	// Escape closes the cards without moving the pointer (WCAG 1.4.13). A key a menu
	// or dialog already handled is theirs.
	function onkeydown(event: KeyboardEvent) {
		if (event.key !== 'Escape' || event.defaultPrevented) return;
		if (hover.pinned || hover.current) hover.dismiss();
	}
</script>

<svelte:window {onkeydown} />

{#if hoverCard}
	<Popup
		lnglat={hoverCard.lngLat}
		closeButton={false}
		closeOnClick={false}
		offset={12}
		class="ghsci-tooltip-popup"
	>
		<FeatureTooltip
			descriptor={hoverCard.tooltip}
			properties={hoverCard.properties}
			aggregate={hoverCard.aggregate}
		/>
	</Popup>
{/if}
{#if pinCard}
	<!-- Anchored where it was clicked, so it moves with the map. Focus stays on the
		 map, so its keyboard panning keeps working. -->
	<Popup
		lnglat={pinCard.lngLat}
		closeButton={false}
		closeOnClick={false}
		focusAfterOpen={false}
		offset={12}
		class="ghsci-tooltip-popup is-pinned"
	>
		<FeatureTooltip
			descriptor={pinCard.tooltip}
			properties={pinCard.properties}
			aggregate={pinCard.aggregate}
			onclose={hover.unpin}
		/>
	</Popup>
{/if}
<div class="sr-only" aria-live="polite" data-testid="map-card-live">{pinnedText}</div>

<style>
	/* The hover tooltip must not eat pointer events, or moving onto it fires the
	   map's mouseout and the tooltip flickers. */
	:global(.ghsci-tooltip-popup) {
		pointer-events: none;
	}

	/* A pinned card is read, selected and closed: it takes the pointer. */
	:global(.ghsci-tooltip-popup.is-pinned) {
		pointer-events: auto;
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
