<script lang="ts">
	import type {
		ControlPosition,
		FitBoundsOptions,
		Map as MlMap,
		MapSourceDataEvent
	} from 'maplibre-gl';
	import { tick, type Snippet } from 'svelte';
	import { AttributionControl, MapLibre, NavigationControl } from 'svelte-maplibre-gl';
	// MapLibre 6 runs its worker from a separate module; this points it at the
	// bundled copy, so the CSP needs no blob: worker.
	import 'svelte-maplibre-gl/vite';
	// MapLibre's stylesheet, which only a page with a map loads.
	import './maplibreStyles';
	import { AlertTriangle, Check, Crosshair, Map as MapIcon } from '@lucide/svelte';
	import { applyAuthStatus } from '#lib/api/client.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import * as DropdownMenu from '#lib/components/ui/dropdown-menu/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { cn } from '#lib/utils.js';
	import {
		BASEMAP_CONFIG,
		BASEMAP_ORIGIN,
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
		veilWhileLoading = false,
		interactive = true,
		attributionPosition = 'bottom-right',
		compactAttribution = true,
		credits = [],
		showFitControl = false,
		onFit,
		controlsSide = 'left',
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
		/** Once revealed, blur the map while `loading` again: a re-fetch keeps the
		 *  map in view instead of hiding it behind the opaque curtain. */
		veilWhileLoading?: boolean;
		/** Allow pan and zoom. A preview that only depicts turns it off. */
		interactive?: boolean;
		/** Where the compact credit sits, clear of anything overlaid on the map. */
		attributionPosition?: ControlPosition;
		/** The credit folds behind a button. Off keeps its text in view. */
		compactAttribution?: boolean;
		/** The credits of the project data drawn, as HTML (`creditHtml`), shown
		 *  before the basemap's own. */
		credits?: string[];
		showFitControl?: boolean;
		/** The reader asked for the whole content back. */
		onFit?: () => void;
		/** The edge the control group stands at, clear of anything over the map. */
		controlsSide?: 'left' | 'right';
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

	// What the banner over the map says, and whether the next basemap load clears it.
	let failure = $state<{ message: string; basemap?: boolean; sourceId?: string } | null>(null);
	// The sources whose data the server no longer has; the banner over them goes when
	// the last leaves the map (switched off, or replaced by a new run's).
	let withdrawn = $state.raw<string[]>([]);
	const banner = $derived(withdrawn.length ? m.map_layers_withdrawn() : failure?.message);
	// Style precedence: a pick from the style menu (session-local, never
	// persisted) beats the theme's default basemap. So the map opens on a canvas
	// that matches the app theme and follows it live, but a user who chose a style
	// keeps it across theme flips.
	let userStyle = $state<string | null>(null);
	const activeStyle = $derived(userStyle ?? defaultBasemapStyleFor(themeStore.resolved).url);
	const hasContentBounds = $derived(isValidBbox(contentBounds));
	// The Map display menu is on every interactive map; a preview that only depicts
	// has it only when asked for the basemap choice.
	const showMapDisplay = $derived(
		(showStyleControl || interactive) && (viewControl || showStyleControl)
	);
	const veiled = $derived(veilWhileLoading && loading);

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

	// The view the user picked (session-local, like the basemap). Without the view
	// control the map is flat, whatever was picked, and eases back when it goes off.
	let chosenView = $state<MapView>('flat');
	const view = $derived(viewControl ? chosenView : 'flat');
	let appliedView: MapView = 'flat';
	$effect(() => {
		if (!map) return;
		const target = map;
		if (view !== appliedView) {
			appliedView = view;
			applyMapView(target, view);
		}
		// A new basemap style drops the building layer: put it back on each load.
		const sync = () => syncBuildings(target, view === 'buildings');
		sync();
		target.on('style.load', sync);
		return () => target.off('style.load', sync);
	});

	// Another page's turn (`mapStage`) comes with another `fitKey`: the buildings go
	// back over what it draws, and what went wrong on the page before is not said here.
	$effect(() => {
		void fitKey;
		const on = map;
		failure = null;
		// Once its layers are on the map, which svelte-maplibre-gl adds in a microtask.
		if (on) void tick().then(() => on.style && raiseBuildings(on));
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
			failure = { message: 'The basemap could not be loaded.', basemap: true };
		} else if (action.kind === 'layer') {
			console.error(`Map source ${action.sourceId} failed:`, event.error);
			failure = {
				message: `The ${layerName(action.sourceId)} layer could not be loaded.`,
				sourceId: action.sourceId
			};
		} else {
			console.error('Map error:', event.error ?? event);
			failure = { message: 'The map hit an error and may be incomplete.' };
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

	function chooseStyle(url: string): void {
		userStyle = url;
	}
</script>

{#snippet radio(value: string, label: string)}
	<DropdownMenu.RadioItem
		{value}
		class="data-highlighted:bg-accent data-highlighted:text-accent-foreground flex h-8 w-full cursor-pointer items-center justify-between rounded-md px-2 text-sm"
	>
		{#snippet children({ checked })}
			<span>{label}</span>
			{#if checked}
				<Check class="size-4" />
			{/if}
		{/snippet}
	</DropdownMenu.RadioItem>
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
		style={activeStyle}
		class="h-full w-full"
		center={BASEMAP_CONFIG.initialCenter}
		zoom={BASEMAP_CONFIG.initialZoom}
		{interactive}
		autoloadGlobalCss={false}
		attributionControl={false}
		onerror={onMapError}
		onload={collapseAttribution}
	>
		<!-- The basemap style credits the basemap; `credits` the project's data, from
		     the server's attribution registry (the one the report prints). -->
		<AttributionControl
			compact={compactAttribution}
			position={attributionPosition}
			customAttribution={credits}
		/>
		<!-- Added after the credit, so it stacks above it, and is tabbed to first. -->
		{#if showNavigationControl && interactive}
			<NavigationControl position={attributionPosition} />
		{/if}
		{@render children?.()}
	</MapLibre>

	{#if reveal}
		<!-- Anti-flicker curtain: opaque until the first frame settles (`idle` =
		     camera done + tiles loaded), then fades out and lets clicks through —
		     so the world→region jump and tile pop-in are never seen. The state
		     machine is shared (MapCamera); only this markup is shell-specific. -->
		<div
			class={cn(
				'absolute inset-0 z-20 flex items-center justify-center',
				// Down at once, and lifted slowly.
				camera.revealed ? 'transition-all duration-500' : 'bg-card opacity-100',
				camera.revealed && veiled && 'bg-background/50 pointer-events-none backdrop-blur-sm',
				camera.revealed && !veiled && 'pointer-events-none opacity-0'
			)}
			role="status"
			aria-live="polite"
			aria-hidden={camera.revealed && !veiled}
			data-testid="map-curtain"
			data-revealed={camera.revealed && !veiled}
		>
			{#if !camera.revealed || veiled}
				<span class="appear-late text-muted-foreground flex items-center gap-2 text-sm font-medium">
					<Spinner class="size-4" aria-hidden="true" />
					Loading map…
				</span>
			{/if}
		</div>
	{/if}

	{#if showFitControl || showMapDisplay || controls}
		<div
			class={cn(
				'absolute top-1/2 z-10 flex max-w-[calc(100%-1.5rem)] -translate-y-1/2 items-center gap-2 sm:max-w-none',
				controlsSide === 'left' ? 'left-3' : 'right-3'
			)}
			aria-label="Map controls"
		>
			<div
				class="border-border bg-popover/95 text-popover-foreground flex flex-col items-center gap-1 rounded-lg border p-1 shadow-xl shadow-black/30 backdrop-blur"
			>
				{#if showFitControl}
					<Button
						variant="ghost"
						size="icon-sm"
						class="hover:bg-accent hover:text-accent-foreground"
						onclick={fitContent}
						disabled={!hasContentBounds}
						aria-label="Fit map to content"
						title="Fit map to content"
					>
						<Crosshair />
					</Button>
				{/if}

				{#if showMapDisplay}
					<!-- A menu of radio items (bits-ui): focus moves into it on open, the
						 arrow keys walk the options, Escape closes it, and focus returns to
						 this button. It is portalled, so the map's overflow cannot clip it. -->
					<DropdownMenu.Root>
						<DropdownMenu.Trigger
							class="hover:bg-accent hover:text-accent-foreground"
							aria-label={m.map_display()}
							title={m.map_display()}
						>
							<MapIcon />
						</DropdownMenu.Trigger>
						<DropdownMenu.Content
							side="right"
							align="center"
							sideOffset={8}
							class="bg-popover/95 w-44 rounded-lg p-1 shadow-xl shadow-black/30 backdrop-blur"
						>
							{#if viewControl}
								<DropdownMenu.Group>
									<DropdownMenu.GroupHeading class="text-muted-foreground px-2 py-1 text-xs">
										{m.map_view()}
									</DropdownMenu.GroupHeading>
									<DropdownMenu.RadioGroup
										aria-label={m.map_view()}
										value={chosenView}
										onValueChange={(v) => (chosenView = v as MapView)}
									>
										{#each MAP_VIEWS as option (option.value)}
											{@render radio(option.value, option.label)}
										{/each}
									</DropdownMenu.RadioGroup>
								</DropdownMenu.Group>
							{/if}
							{#if viewControl && showStyleControl}
								<DropdownMenu.Separator />
							{/if}
							{#if showStyleControl}
								<DropdownMenu.Group>
									<DropdownMenu.GroupHeading class="text-muted-foreground px-2 py-1 text-xs">
										{m.map_basemap()}
									</DropdownMenu.GroupHeading>
									<DropdownMenu.RadioGroup
										aria-label={m.map_basemap()}
										value={activeStyle}
										onValueChange={chooseStyle}
									>
										{#each OPENFREEMAP_STYLES as option (option.id)}
											{@render radio(option.url, option.label)}
										{/each}
									</DropdownMenu.RadioGroup>
								</DropdownMenu.Group>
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
			<div
				class="bg-card/95 text-card-foreground border-border flex max-w-md items-start gap-2 rounded-lg border px-3 py-2 text-sm shadow-lg backdrop-blur"
				role="status"
			>
				<AlertTriangle class="text-muted-foreground mt-0.5 h-4 w-4 shrink-0" />
				<span>{banner}</span>
			</div>
		</div>
	{/if}
</div>
