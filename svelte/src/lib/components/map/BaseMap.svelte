<script lang="ts">
	import type { FitBoundsOptions, Map as MlMap } from 'maplibre-gl';
	import type { Snippet } from 'svelte';
	import { MapLibre } from 'svelte-maplibre-gl';
	import { AlertTriangle, Check, Crosshair, Map as MapIcon } from '@lucide/svelte';
	import { Button } from '$lib/components/ui/button';
	import { cn } from '$lib/utils';
	import { BASEMAP_CONFIG, OPENFREEMAP_STYLES, type BasemapStyleOption } from './basemap';
	import { fitMapToBbox, isValidBbox, type MapBbox } from './mapCamera';

	let {
		map = $bindable(),
		style = BASEMAP_CONFIG.styleUrl,
		center = BASEMAP_CONFIG.initialCenter,
		zoom = BASEMAP_CONFIG.initialZoom,
		contentBounds = null,
		fitOptions = {},
		showFitControl = false,
		showStyleControl = false,
		styleOptions = OPENFREEMAP_STYLES,
		class: className = 'h-full w-full',
		children
	}: {
		map?: MlMap;
		style?: string;
		center?: [number, number];
		zoom?: number;
		contentBounds?: MapBbox | null;
		fitOptions?: FitBoundsOptions;
		showFitControl?: boolean;
		showStyleControl?: boolean;
		styleOptions?: BasemapStyleOption[];
		class?: string;
		children?: Snippet;
	} = $props();

	let errorMessage = $state<string | null>(null);
	let activeStyle = $state(BASEMAP_CONFIG.styleUrl);
	let styleMenuOpen = $state(false);
	const hasContentBounds = $derived(isValidBbox(contentBounds));

	$effect(() => {
		activeStyle = style;
	});

	function onMapError(event: { error?: Error }): void {
		const message = event.error?.message ?? '';
		const recoverableResourceError = /abort|cancel|fetch|glyph|sprite|source|tile|timed out/i.test(
			message
		);
		if (recoverableResourceError) {
			console.warn('Recoverable map resource error:', event.error ?? event);
			return;
		}
		errorMessage = message || 'The basemap could not be loaded.';
		console.error('Map error:', event.error ?? event);
	}

	function fitContent(): void {
		fitMapToBbox(map, contentBounds, { padding: 40, maxZoom: 14, animate: true, ...fitOptions });
	}

	function chooseStyle(url: string): void {
		activeStyle = url;
		styleMenuOpen = false;
	}
</script>

<div class={cn('relative overflow-hidden', className)}>
	<MapLibre bind:map style={activeStyle} class="h-full w-full" {center} {zoom} onerror={onMapError}>
		{@render children?.()}
	</MapLibre>

	{#if showFitControl || showStyleControl}
		<div
			class="absolute left-3 top-1/2 z-10 flex max-w-[calc(100%-1.5rem)] -translate-y-1/2 items-center gap-2 sm:max-w-none"
			aria-label="Map controls"
		>
			<div
				class="flex flex-col items-center gap-1 rounded-lg border border-white/15 bg-zinc-950/95 p-1 text-white shadow-xl shadow-black/30 backdrop-blur"
			>
				{#if showFitControl}
					<Button
						variant="ghost"
						size="icon-sm"
						class="text-white hover:bg-white/15 hover:text-white"
						onclick={fitContent}
						disabled={!hasContentBounds}
						aria-label="Fit map to content"
						title="Fit map to content"
					>
						<Crosshair />
					</Button>
				{/if}

				{#if showStyleControl}
					<Button
						variant="ghost"
						size="icon-sm"
						class="text-white hover:bg-white/15 hover:text-white"
						onclick={() => (styleMenuOpen = !styleMenuOpen)}
						aria-label="Change basemap style"
						aria-expanded={styleMenuOpen}
						title="Change basemap style"
					>
						<MapIcon />
					</Button>
				{/if}
			</div>

			{#if showStyleControl && styleMenuOpen}
				<div
					class="w-36 overflow-hidden rounded-lg border border-white/15 bg-zinc-950/95 p-1 text-white shadow-xl shadow-black/30 backdrop-blur"
					role="menu"
					aria-label="Basemap style"
				>
					{#each styleOptions as option (option.id)}
						<button
							type="button"
							class={cn(
								'flex h-8 w-full items-center justify-between rounded-md px-2 text-left text-sm text-white transition-colors hover:bg-white/15',
								activeStyle === option.url && 'bg-white/10'
							)}
							role="menuitemradio"
							aria-checked={activeStyle === option.url}
							onclick={() => chooseStyle(option.url)}
						>
							<span>{option.label}</span>
							{#if activeStyle === option.url}
								<Check class="h-4 w-4" />
							{/if}
						</button>
					{/each}
				</div>
			{/if}
		</div>
	{/if}

	{#if errorMessage}
		<div class="pointer-events-none absolute inset-x-3 top-3 z-10 flex justify-center">
			<div
				class="bg-card/95 text-card-foreground border-border flex max-w-md items-start gap-2 rounded-lg border px-3 py-2 text-sm shadow-lg backdrop-blur"
				role="status"
			>
				<AlertTriangle class="text-muted-foreground mt-0.5 h-4 w-4 shrink-0" />
				<span>Map tiles are temporarily unavailable.</span>
			</div>
		</div>
	{/if}
</div>

<style>
	/* The hover tooltip must not eat pointer events, or moving onto it fires the
	   map's mouseout and the tooltip flickers. */
	:global(.ghsci-tooltip-popup) {
		pointer-events: none;
	}

	/* Neutralize MapLibre's default popup chrome. The tooltip card owns its theme,
	   border, and shadow so it remains readable on the app's dark canvas. */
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
