<script lang="ts">
	import type {
		ControlPosition,
		FitBoundsOptions,
		Map as MlMap,
		MapSourceDataEvent,
		StyleSpecification
	} from 'maplibre-gl';
	import { setContext, tick, type Snippet } from 'svelte';
	import { MediaQuery } from 'svelte/reactivity';
	import { AttributionControl, MapLibre, NavigationControl } from 'svelte-maplibre-gl';
	// MapLibre 6 runs its worker from a separate module; this points it at the
	// bundled copy, so the CSP needs no blob: worker.
	import 'svelte-maplibre-gl/vite';
	// MapLibre's stylesheet, which only a page with a map loads.
	import './maplibreStyles';
	import { Check, Crosshair, Map as MapIcon, Minus, Plus } from '@lucide/svelte';
	import { applyAuthStatus } from '#lib/api/client.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import * as DropdownMenu from '#lib/components/ui/dropdown-menu/index.js';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import { MapNotice } from '#lib/components/ui/map-notice/index.js';
	import { cn, PHONE_LAYOUT } from '#lib/utils.js';
	import {
		BASEMAP_CONFIG,
		BASEMAP_ORIGIN,
		DARK_BASEMAP,
		defaultBasemapStyleFor,
		OPENFREEMAP_STYLES
	} from './basemap';
	import { themeStore } from '#lib/stores/theme.svelte.js';
	import { fitMapToBbox, isValidBbox, type MapBbox } from './mapCamera';
	import { MapCamera } from './mapCamera.svelte';
	import { classifyMapError, isWithdrawn } from './mapErrors';
	import {
		applyMapView,
		MAP_VIEWS,
		syncBuildings,
		raiseBuildings,
		savedMapView,
		saveMapView,
		viewCamera,
		type MapView
	} from './mapView';
	import * as m from '#lib/paraglide/messages.js';
	import { CATALOG_BY_ID } from '#lib/components/layers/layerCatalog.js';

	let {
		map = $bindable(),
		contentBounds = null,
		fitOptions = {},
		autoFit = false,
		autoFitOptions,
		refit = true,
		fitKey = null,
		reveal = false,
		loading = false,
		waiting = null,
		interactive = true,
		attributionPosition = 'bottom-right',
		credits = [],
		showFitControl = false,
		onFit,
		controlsSide = 'left',
		controlsTop = null,
		showStyleControl = false,
		showNavigationControl = false,
		viewControl = true,
		controls,
		class: className = 'h-full w-full',
		children
	}: {
		map?: MlMap;
		contentBounds?: MapBbox | null;
		fitOptions?: FitBoundsOptions;
		/** Auto-frame `contentBounds` once per `fitKey` (preserves user pan/zoom). */
		autoFit?: boolean;
		/** fitBounds options for that auto-framing; the camera's defaults otherwise. */
		autoFitOptions?: FitBoundsOptions;
		/** Auto-frame new bounds at all. Off for a boundary the user just drew: they
		 *  are looking at the shape they made, and re-framing would pull the view
		 *  out from under the cursor. The fit control still frames on request. */
		refit?: boolean;
		/** Stable identity of the framing target (e.g. project id). */
		fitKey?: string | null;
		/** Cover the map with an opaque curtain until the first frame settles. */
		reveal?: boolean;
		/** The framing target is still being fetched (gates the reveal fallback). */
		loading?: boolean;
		/** What the map is waiting for (e.g. "Loading Walkability…"), said over the map,
		 *  which stays in view, faded. Null: nothing. */
		waiting?: string | null;
		/** Allow pan and zoom. A preview that only depicts turns it off. */
		interactive?: boolean;
		/** Where the compact credit sits, clear of anything overlaid on the map. */
		attributionPosition?: ControlPosition;
		/** The credits of the project data drawn, as HTML (`creditHtml`), shown
		 *  before the basemap's own. */
		credits?: string[];
		showFitControl?: boolean;
		/** The reader asked for the whole content back. */
		onFit?: () => void;
		/** The edge the control group stands at, clear of anything over the map. */
		controlsSide?: 'left' | 'right';
		/** How far down that edge, in px, on a map whose foot is covered; null: the middle. */
		controlsTop?: number | null;
		showStyleControl?: boolean;
		/** MapLibre's zoom and compass buttons, beside the credit. An interactive map
		 *  only; its keyboard handler (arrows pan, + and − zoom) is on either way. */
		showNavigationControl?: boolean;
		/** Offer the 2D / Tilted / 3D buildings choice in the Map display menu. An
		 *  editing map turns it off while the user draws: the map eases back to 2D. */
		viewControl?: boolean;
		/** Extra buttons in the left control group, under the built-in ones. */
		controls?: Snippet;
		class?: string;
		children?: Snippet;
	} = $props();

	// Two fingers zoom a phone's map; they rotate it too, so the compass stays.
	const phone = new MediaQuery(PHONE_LAYOUT, false);

	// What the banner over the map says, and whether the next basemap load clears it.
	let failure = $state<{ message: string; basemap?: boolean; sourceId?: string } | null>(null);
	// The sources whose data the server no longer has; the banner over them goes when
	// the last leaves the map (switched off, or replaced by a new run's).
	let withdrawn = $state.raw<string[]>([]);
	const banner = $derived(withdrawn.length ? m.map_layers_withdrawn() : failure?.message);
	// The names of MapLibre's own controls, read once as the map is made: a change of
	// language reloads the page.
	const mapLocale = {
		'Map.Title': m.map_title(),
		'NavigationControl.ZoomIn': m.map_zoom_in(),
		'NavigationControl.ZoomOut': m.map_zoom_out(),
		'NavigationControl.ResetBearing': m.map_reset_north(),
		'AttributionControl.ToggleAttribution': m.map_toggle_attribution()
	};
	// Style precedence: a pick from the style menu (session-local, never
	// persisted) beats the theme's default basemap. So the map opens on a canvas
	// that matches the app theme and follows it live, but a user who chose a style
	// keeps it across theme flips.
	let userStyle = $state<string | null>(null);
	const activeStyle = $derived(userStyle ?? defaultBasemapStyleFor(themeStore.resolved).url);
	// For the children: which basemap they draw on is the reader's to pick.
	const shownStyle = $derived(
		userStyle
			? OPENFREEMAP_STYLES.find((style) => style.url === userStyle)
			: defaultBasemapStyleFor(themeStore.resolved)
	);
	setContext(DARK_BASEMAP, () => shownStyle?.id === 'dark');
	// Asked for again by way of an empty one: MapLibre applies only what differs, so the
	// same style alone would fetch nothing. The app's layers stay through both.
	const NO_BASEMAP: StyleSpecification = { version: 8, sources: {}, layers: [] };
	let reloading = $state(false);
	async function reloadBasemap(): Promise<void> {
		failure = null;
		reloading = true;
		await tick();
		reloading = false;
	}
	const hasContentBounds = $derived(isValidBbox(contentBounds));
	// The Map display menu is on every interactive map; a preview that only depicts
	// has it only when asked for the basemap choice.
	const showMapDisplay = $derived(
		(showStyleControl || interactive) && (viewControl || showStyleControl)
	);

	// One-shot keyed framing + reveal-on-settle, shared with every map shell.
	const camera = new MapCamera();
	$effect(() => {
		if (!autoFit) return;
		camera.sync(map, refit ? contentBounds : null, fitKey, {
			loading,
			// In the view the user picked: a fit alone keeps whatever tilt the map has.
			fit: { ...viewCamera(view), ...autoFitOptions }
		});
	});
	$effect(() => () => camera.dispose());

	// The view the user picked, kept on the device; `MAP_DEFAULTS`'s until they pick. Without the view
	// control the map is flat, whatever was picked, and eases back when it goes off.
	let chosenView = $state<MapView>(savedMapView());
	const view = $derived(viewControl ? chosenView : 'flat');
	let appliedView: MapView | null = null;
	$effect(() => {
		if (!map) return;
		const target = map;
		if (appliedView === null) {
			// A new map is in its view at once: a first fit would stop an eased move.
			appliedView = view;
			target.jumpTo(viewCamera(view));
		} else if (view !== appliedView) {
			appliedView = view;
			applyMapView(target, view);
		}
		// A new basemap style drops the building layer: put it back on each load.
		const sync = () => syncBuildings(target, view === 'buildings');
		sync();
		target.on('style.load', sync);
		// A page adds its layers when its data arrives, long after the buildings: they
		// go back on top at each change of the style.
		const raise = () => raiseBuildings(target);
		target.on('styledata', raise);
		return () => {
			target.off('style.load', sync);
			target.off('styledata', raise);
		};
	});

	// Another page's turn (`mapStage`) comes with another `fitKey`: what went wrong on
	// the page before is not said here.
	$effect(() => {
		void fitKey;
		failure = null;
	});

	// A basemap that loads again (a style pick, a theme flip) takes its banner away.
	$effect(() => {
		if (!map) return;
		const loaded = map;
		const clear = () => {
			if (failure?.basemap) failure = null;
		};
		loaded.on('style.load', clear);
		return () => loaded.off('style.load', clear);
	});

	// The map's settle point, for the timing qualification (tests/e2e/qualification):
	// MapLibre fires `idle` once every tile is loaded and the frame drawn, and a
	// count on the container lets a test wait for the next one after an action.
	$effect(() => {
		if (!map) return;
		const loaded = map;
		let count = 0;
		const onIdle = () => (loaded.getContainer().dataset.idleCount = String(++count));
		loaded.on('idle', onIdle);
		return () => loaded.off('idle', onIdle);
	});

	// A layer's banner goes when its source draws after all, or leaves the map.
	$effect(() => {
		const failed = failure?.sourceId;
		if (!map || !failed) return;
		const loaded = map;
		const drawn = (event: MapSourceDataEvent) => {
			if (event.sourceId === failed && (event.tile || event.sourceDataType === 'content'))
				failure = null;
		};
		const gone = () => {
			if (!loaded.getSource(failed)) failure = null;
		};
		loaded.on('sourcedata', drawn);
		loaded.on('styledata', gone);
		return () => {
			loaded.off('sourcedata', drawn);
			loaded.off('styledata', gone);
		};
	});

	$effect(() => {
		if (!map || !withdrawn.length) return;
		const loaded = map;
		const prune = () => {
			const left = withdrawn.filter((id) => loaded.getSource(id));
			if (left.length < withdrawn.length) withdrawn = left;
		};
		loaded.on('styledata', prune);
		return () => loaded.off('styledata', prune);
	});

	async function noteWithdrawn(error: unknown, sourceId: string): Promise<void> {
		if (withdrawn.includes(sourceId) || !(await isWithdrawn(error))) return;
		if (map?.getSource(sourceId) && !withdrawn.includes(sourceId))
			withdrawn = [...withdrawn, sourceId];
	}

	function layerName(sourceId: string): string {
		const id = sourceId.replace(/^mvt-/, '');
		return CATALOG_BY_ID[id]?.name ?? id;
	}

	function onMapError(event: { error?: unknown; sourceId?: string }): void {
		const action = classifyMapError(event, BASEMAP_ORIGIN);
		if (action.kind === 'ignore') return;
		if (action.kind === 'unauthorized') {
			// The worker's request, refused as the API client's would be: to sign in.
			applyAuthStatus(401, action.url);
		} else if (action.kind === 'transient') {
			console.warn('A map request failed; it may succeed if asked again:', event.error);
			if (event.sourceId) void noteWithdrawn(event.error, event.sourceId);
		} else if (action.kind === 'basemap') {
			// A third party's outage, not a defect here: the app's data still draws.
			console.warn('The basemap could not be loaded:', event.error);
			failure = { message: m.map_basemap_failed(), basemap: true };
		} else if (action.kind === 'layer') {
			console.error(`Map source ${action.sourceId} failed:`, event.error);
			failure = {
				message: m.map_layer_failed({ layer: layerName(action.sourceId) }),
				sourceId: action.sourceId
			};
		} else {
			console.error('Map error:', event.error ?? event);
			failure = { message: m.map_incomplete() };
		}
	}

	// MapLibre's compact credit opens expanded and only minimizes on a resize, so a
	// map that never resizes shows the full credit line over its content for good.
	// Collapse it once: the credit stays one click away, which is what compact
	// attribution is for.
	function collapseAttribution(): void {
		map
			?.getContainer()
			.querySelector('.maplibregl-ctrl-attrib.maplibregl-compact')
			?.classList.remove('maplibregl-compact-show');
	}

	// The control is built anew whenever its credits change, and opens again.
	$effect(() => {
		if (map && credits.length) void tick().then(collapseAttribution);
	});

	function fitContent(): void {
		fitMapToBbox(map, contentBounds, { animate: true, ...fitOptions });
		onFit?.();
	}
</script>

{#snippet choice(
	heading: string,
	value: string,
	options: readonly { value: string; label: string }[],
	onValueChange: (value: string) => void
)}
	<DropdownMenu.Group>
		<DropdownMenu.GroupHeading class="text-muted-foreground px-2 py-1.5 text-xs">
			{heading}
		</DropdownMenu.GroupHeading>
		<DropdownMenu.RadioGroup aria-label={heading} {value} {onValueChange}>
			{#each options as option (option.value)}
				<DropdownMenu.RadioItem
					value={option.value}
					class="data-highlighted:bg-accent data-highlighted:text-accent-foreground flex items-center justify-between gap-2 rounded-sm px-2 py-1.5 text-sm pointer-coarse:min-h-11"
				>
					{#snippet children({ checked })}
						<span>{option.label}</span>
						{#if checked}
							<Check class="size-4" />
						{/if}
					{/snippet}
				</DropdownMenu.RadioItem>
			{/each}
		</DropdownMenu.RadioGroup>
	</DropdownMenu.Group>
{/snippet}

<!-- `isolate`: its layers order themselves only against each other. The curtain covers
     the map, never what a page puts over it. -->
<div class={cn('relative isolate overflow-hidden', className)}>
	<!-- `autoloadGlobalCss={false}`: svelte-maplibre-gl injects maplibre's stylesheet
	     from unpkg unless it finds a `link[href$="/maplibre-gl.css"]`. Ours is bundled
	     with the map (`maplibreStyles.ts`) rather than a <link>, so the guard misses it
	     and the CDN copy would be requested on every map, where the CSP (rightly)
	     blocks it. The styles are already present; only the redundant request goes. -->
	<MapLibre
		bind:map
		style={reloading ? NO_BASEMAP : activeStyle}
		class="h-full w-full"
		center={BASEMAP_CONFIG.initialCenter}
		zoom={BASEMAP_CONFIG.initialZoom}
		{interactive}
		locale={mapLocale}
		autoloadGlobalCss={false}
		attributionControl={false}
		onerror={onMapError}
		onload={collapseAttribution}
	>
		<!-- The basemap style credits the basemap; `credits` the project's data, from
		     the server's attribution registry (the one the report prints). -->
		<AttributionControl compact position={attributionPosition} customAttribution={credits} />
		<!-- Added after the credit, so it stacks above it, and is tabbed to first. -->
		{#if showNavigationControl && interactive}
			<!-- MapLibre reads its options once. -->
			{#key phone.current}
				<NavigationControl position={attributionPosition} showZoom={!phone.current} />
			{/key}
		{/if}
		{@render children?.()}
	</MapLibre>

	{#if reveal}
		<!-- Anti-flicker curtain: opaque until the first frame settles (`idle` =
		     camera done + tiles loaded), then fades out and lets clicks through —
		     so the world→region jump and tile pop-in are never seen. The state
		     machine is shared (MapCamera); only this markup is shell-specific. -->
		<div
			class={[
				'bg-card absolute inset-0 z-20',
				// Down at once, and lifted slowly.
				camera.revealed && 'pointer-events-none opacity-0 transition-opacity duration-500'
			]}
			data-testid="map-curtain"
			data-revealed={camera.revealed}
		></div>
	{/if}
	<LoadingState
		size="over"
		message={waiting ?? m.map_loading()}
		covered={typeof fitOptions?.padding === 'object' ? fitOptions.padding : undefined}
		loading={waiting !== null || (reveal && !camera.revealed)}
	/>

	{#if showFitControl || showMapDisplay || controls}
		<div
			class={cn(
				'absolute z-10 flex max-w-[calc(100%-1.5rem)] items-center gap-2 sm:max-w-none',
				controlsTop === null && 'top-1/2 -translate-y-1/2',
				controlsSide === 'left' ? 'left-3' : 'right-3'
			)}
			style:top={controlsTop === null ? undefined : `${controlsTop}px`}
			data-map-controls
			aria-label={m.map_controls()}
		>
			<div
				class={[
					'border-border bg-popover/95 text-popover-foreground flex flex-col items-center gap-1 rounded-lg border p-1 shadow-xl shadow-black/30 backdrop-blur',
					// A phone on its side has no height for a column over a covered foot.
					controlsTop !== null && '[@media(height<30rem)_and_(width>=30rem)]:flex-row'
				]}
			>
				{#if showFitControl}
					<Button
						variant="ghost"
						size="icon-sm"
						onclick={fitContent}
						disabled={!hasContentBounds}
						aria-label={m.map_fit()}
						title={m.map_fit()}
					>
						<Crosshair />
					</Button>
				{/if}

				{#if showMapDisplay}
					<!-- A menu of radio items (bits-ui): focus moves into it on open, the
						 arrow keys walk the options, Escape closes it, and focus returns to
						 this button. It is portalled, so the map's overflow cannot clip it. -->
					<DropdownMenu.Root>
						<DropdownMenu.Trigger aria-label={m.map_display()} title={m.map_display()}>
							<MapIcon />
						</DropdownMenu.Trigger>
						<DropdownMenu.Content side="right" align="center" sideOffset={8}>
							<!-- A phone has no zoom buttons: one finger, or a keyboard, zooms here. -->
							{#if showNavigationControl && interactive && phone.current}
								<DropdownMenu.Item closeOnSelect={false} onSelect={() => map?.zoomIn()}>
									<Plus />
									{m.map_zoom_in()}
								</DropdownMenu.Item>
								<DropdownMenu.Item closeOnSelect={false} onSelect={() => map?.zoomOut()}>
									<Minus />
									{m.map_zoom_out()}
								</DropdownMenu.Item>
								<DropdownMenu.Separator />
							{/if}
							{#if viewControl}
								{@render choice(m.map_view(), chosenView, MAP_VIEWS, (picked) =>
									saveMapView((chosenView = picked as MapView))
								)}
							{/if}
							{#if viewControl && showStyleControl}
								<DropdownMenu.Separator />
							{/if}
							{#if showStyleControl}
								{@render choice(
									m.map_basemap(),
									activeStyle,
									OPENFREEMAP_STYLES.map(({ url, label }) => ({ value: url, label })),
									(url) => (userStyle = url)
								)}
							{/if}
						</DropdownMenu.Content>
					</DropdownMenu.Root>
				{/if}
				{@render controls?.()}
			</div>
		</div>
	{/if}

	{#if banner}
		<div class="pointer-events-none absolute inset-x-3 top-3 z-10 flex justify-center">
			<MapNotice
				tone="warning"
				message={banner}
				actionLabel={failure?.basemap && !withdrawn.length ? m.try_again() : undefined}
				onAction={reloadBasemap}
			/>
		</div>
	{/if}
</div>
