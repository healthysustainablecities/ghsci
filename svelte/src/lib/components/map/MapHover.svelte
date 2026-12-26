<script lang="ts">
	// The hover overlay for any map: mount it inside <BaseMap> with the map's
	// hover-interactive layers, keyed by MapLibre layer id, and it highlights the
	// feature under the pointer and shows that layer's tooltip, if it has one. A
	// click or tap pins the card (touch has no hover); its close button, Escape, or
	// a click on nothing inspectable closes it, and a screen reader hears it. From
	// the keyboard, Enter on the focused map pins the card of what is at its centre,
	// which a crosshair marks while the map has keyboard focus.
	//
	//   <BaseMap …>
	//     <GeoJSONSource id="stops" data={…} promoteId="id">
	//       <CircleLayer id="stops:circle" paint={circlePaint(…)} />
	//     </GeoJSONSource>
	//     <MapHover layers={new Map([['stops:circle', { tooltip: CATALOG_BY_ID.pt_stop.tooltip }]])} />
	//   </BaseMap>
	//
	// The highlight needs the source's `promoteId` (a stable feature id) and paint
	// built with `hoverCase()` (`layers/paint.ts`); the map must be interactive. A
	// placed hit (a value raster's cell) is outlined here instead.
	// Precedence is draw order: the topmost layer drawn under the pointer answers.
	import { GeoJSONSource, getMapContext, LineLayer, Popup } from 'svelte-maplibre-gl';

	import { HOVER_ACCENT } from '#lib/components/layers/paint.js';
	import { themeStore } from '#lib/stores/theme.svelte.js';

	import * as m from '#lib/paraglide/messages.js';
	import {
		createFeatureHover,
		sameFeature,
		type HoveredFeature,
		type HoverLayer
	} from './featureHover.svelte';
	import FeatureTooltip from './FeatureTooltip.svelte';
	import { tooltipRows, tooltipTitle } from './tooltip';

	let {
		layers,
		onRead
	}: { layers: ReadonlyMap<string, HoverLayer>; onRead?: (points: [number, number][]) => void } =
		$props();

	const mapContext = getMapContext();
	const hover = createFeatureHover(() => mapContext.map ?? undefined, { layers: () => layers });

	$effect(() => {
		onRead?.(
			[hover.current, hover.pinned].flatMap((hit) =>
				hit?.layer.slot === 'result' ? [hit.lngLat] : []
			)
		);
	});

	// The map's keys, told to a screen reader when it lands on the map.
	const hintId = $props.id();
	$effect(() => {
		const canvas = mapContext.map?.getCanvas();
		if (!canvas) return;
		canvas.setAttribute('aria-describedby', hintId);
		return () => canvas.removeAttribute('aria-describedby');
	});

	// A hit whose layer has a tooltip is a card.
	const card = (f: HoveredFeature | null) =>
		f?.layer.tooltip ? { ...f, tooltip: f.layer.tooltip } : null;
	// No hover card on the pinned feature: a tap is a move and a click, and the pinned
	// card already says it. Nor on what lies under a card being updated, or under the
	// message that a value could not be loaded.
	const pinCard = $derived(card(hover.pinned));
	// A value that could not be loaded is said where it was asked for, as a card.
	const unavailable = $derived(hover.missed?.why === 'unavailable' ? hover.missed : null);
	const hoverCard = $derived(
		sameFeature(hover.current, hover.pinned) || sameFeature(hover.current, hover.over)
			? null
			: card(hover.current)
	);

	// What a screen reader hears when a card is pinned: the card's text in reading order.
	const pinnedText = $derived(
		pinCard
			? [
					tooltipTitle(pinCard.tooltip, pinCard.properties),
					...tooltipRows(pinCard.tooltip, pinCard.properties).map(
						(row) => `${row.label}: ${row.value}`
					),
					hover.updating && m.map_card_updating()
				]
					.filter(Boolean)
					.join('. ')
			: ''
	);

	const missedText = $derived(
		unavailable ? m.map_read_unavailable() : hover.missed ? m.map_read_nothing() : ''
	);

	// The outlines of the placed hits, hovered and pinned.
	const outlines = $derived<GeoJSON.FeatureCollection>({
		type: 'FeatureCollection',
		features: [hover.current, hover.pinned].flatMap((f) =>
			f?.outline
				? [
						{
							type: 'Feature',
							properties: {},
							geometry: { type: 'LineString', coordinates: f.outline }
						}
					]
				: []
		)
	});

	// Escape closes the cards without moving the pointer (WCAG 1.4.13). A key a menu
	// or dialog already handled is theirs.
	function onkeydown(event: KeyboardEvent) {
		if (event.key !== 'Escape' || event.defaultPrevented) return;
		if (hover.pinned || hover.current || hover.missed) hover.dismiss();
	}
</script>

<svelte:window {onkeydown} />

<GeoJSONSource id="map-hover-outline" data={outlines}>
	<LineLayer
		id="map-hover-outline:line"
		paint={{ 'line-color': HOVER_ACCENT[themeStore.resolved], 'line-width': 2 }}
	/>
</GeoJSONSource>

{#if hoverCard}
	<Popup
		lnglat={hoverCard.lngLat}
		closeButton={false}
		closeOnClick={false}
		offset={12}
		class="ghsci-tooltip-popup"
	>
		<FeatureTooltip descriptor={hoverCard.tooltip} properties={hoverCard.properties} />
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
			updating={hover.updating}
			onclose={hover.unpin}
		/>
	</Popup>
{/if}
{#if unavailable}
	<Popup
		lnglat={unavailable.lngLat}
		closeButton={false}
		closeOnClick={false}
		focusAfterOpen={false}
		offset={12}
		class="ghsci-tooltip-popup is-pinned"
	>
		<FeatureTooltip
			descriptor={{ title: m.map_read_unavailable, fields: [] }}
			properties={{}}
			onclose={hover.unpin}
		/>
	</Popup>
{/if}
<!-- Keyed on the reads: Enter on the same card again is said again. The count on
	 it lets a test wait for the read it asked for. -->
<div class="sr-only" aria-live="polite" data-testid="map-card-live" data-reads={hover.reads}>
	{#key hover.reads}{pinnedText || missedText}{/key}
</div>
<div class="sr-only" id={hintId}>{m.map_keys_hint()}</div>
<div class="ghsci-map-reticle" data-testid="map-reticle" aria-hidden="true"></div>

<style>
	/* The hover card must not take the pointer, or moving onto it fires the map's
	   mouseout: the card goes and the cell under it is not read. MapLibre gives the
	   pointer to a popup's content, not its wrapper. A pinned card keeps it: it is
	   read, selected and closed. */
	:global(.ghsci-tooltip-popup:not(.is-pinned) .maplibregl-popup-content) {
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

	/* Where Enter reads: the centre, marked only while the map has keyboard focus.
	   A dark ring on a light one, so it shows on any basemap or class colour. */
	.ghsci-map-reticle {
		position: absolute;
		top: 50%;
		left: 50%;
		z-index: 1;
		display: none;
		width: 1.25rem;
		height: 1.25rem;
		border: 2px solid #000;
		border-radius: 9999px;
		box-shadow: 0 0 0 2px #fff;
		transform: translate(-50%, -50%);
		pointer-events: none;
	}

	:global(.maplibregl-map:has(.maplibregl-canvas:focus-visible)) .ghsci-map-reticle {
		display: block;
	}
</style>
