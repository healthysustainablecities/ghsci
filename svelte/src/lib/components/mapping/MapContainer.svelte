<script lang="ts">
	import bbox from '@turf/bbox';
	import type { Feature, FeatureCollection, Geometry } from 'geojson';
	import type { Map, MapEventType, StyleSpecification } from 'maplibre-gl';
	import type { Snippet } from 'svelte';
	import { MapLibre } from 'svelte-maplibre-gl';

	// Type definitions
	export interface FitBoundsOptions {
		padding?: number;
		maxZoom?: number;
		duration?: number;
	}

	export interface MapContainerProps {
		id?: string;
		class?: string;
		style?: StyleSpecification;
		height?: number | string;
		initialCenter?: [number, number];
		initialZoom?: number;
		fitPadding?: number;
		maxZoom?: number;
		scrollZoom?: boolean;
		dragRotate?: boolean;
		dragPan?: boolean;
		keyboard?: boolean;
		doubleClickZoom?: boolean;
		touchZoomRotate?: boolean;
		bounds?: [[number, number], [number, number]] | null;
		geometry?: Feature | Geometry | FeatureCollection | null;
		onload?: (ev: MapEventType['load']) => void;
		onerror?: (ev: MapEventType['error']) => void;
		onmove?: (ev: MapEventType['move']) => void;
		children?: Snippet;
		[key: string]: any;
	}

	const DEFAULT_FIT_BOUNDS_DURATION = 0;

	const DEFAULT_MAP_STYLE: StyleSpecification = {
		version: 8,
		sources: {
			'carto-dark': {
				type: 'raster',
				tiles: [
					'https://a.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}@2x.png',
					'https://b.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}@2x.png',
					'https://c.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}@2x.png',
					'https://d.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}@2x.png'
				],
				tileSize: 256,
				attribution:
					'&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors &copy; <a href="https://carto.com/attributions">CARTO</a>'
			}
		},
		layers: [
			{
				id: 'carto-dark-layer',
				type: 'raster',
				source: 'carto-dark',
				minzoom: 0,
				maxzoom: 20
			}
		]
	};

	let {
		id,
		class: className,
		style: customStyle,
		height = 630,
		initialCenter = [-95.7, 37.3] as [number, number],
		initialZoom = 3.5,
		fitPadding = 40,
		maxZoom = 18,
		scrollZoom = true,
		dragRotate = true,
		dragPan = true,
		keyboard = true,
		doubleClickZoom = true,
		touchZoomRotate = true,
		bounds = null,
		geometry = null,
		onload,
		onerror,
		onmove,
		children,
		...restProps
	}: MapContainerProps = $props();

	let mapInstance = $state<Map | null>(null);

	// Wrapper state for MapLibre binding
	let mapInstanceForBinding = $state<Map | undefined>(undefined);
	$effect(() => {
		mapInstance = mapInstanceForBinding ?? null;
	});

	// State tracking
	let isInternalUpdate = $state(false);
	let isMapLoaded = $state(false);
	let lastAppliedBounds = $state<[[number, number], [number, number]] | null>(null);
	let lastAppliedGeometry = $state<Feature | Geometry | FeatureCollection | null>(null);

	// NEW: track if user has interacted (zoom, drag, rotate...)
	let hasUserInteracted = $state(false);

	// Theme-aware style
	let resolvedStyle = $derived(customStyle || DEFAULT_MAP_STYLE);

	function isValidGeometry(geom: any): boolean {
		if (!geom || typeof geom !== 'object') {
			return false;
		}
		if (geom.type && geom.coordinates) {
			return typeof geom.type === 'string' && Array.isArray(geom.coordinates);
		}
		if (geom.type === 'Feature' && geom.geometry) {
			return isValidGeometry(geom.geometry);
		}
		if (geom.type === 'FeatureCollection' && Array.isArray(geom.features)) {
			return geom.features.length > 0 && geom.features.every((f: any) => isValidGeometry(f));
		}
		return false;
	}

	function boundsEqual(
		a: [[number, number], [number, number]] | null,
		b: [[number, number], [number, number]] | null
	): boolean {
		if (a === null && b === null) return true;
		if (a === null || b === null) return false;
		const tolerance = 1e-10;
		return (
			Math.abs(a[0][0] - b[0][0]) < tolerance &&
			Math.abs(a[0][1] - b[0][1]) < tolerance &&
			Math.abs(a[1][0] - b[1][0]) < tolerance &&
			Math.abs(a[1][1] - b[1][1]) < tolerance
		);
	}

	function geometryEqual(
		a: Feature | Geometry | FeatureCollection | null,
		b: Feature | Geometry | FeatureCollection | null
	): boolean {
		if (a === null && b === null) return true;
		if (a === null || b === null) return false;
		return JSON.stringify(a) === JSON.stringify(b);
	}

	/**
	 * Map load handler
	 */
	function handleMapLoad(ev: MapEventType['load']): void {
		isMapLoaded = true;

		// NEW: mark user interaction on any navigation start
		const map = ev.target;
		const markUserInteraction = () => {
			hasUserInteracted = true;
		};

		// movestart covers zoom, pan, rotate together, but we can be explicit:
		map.on('movestart', markUserInteraction);
		map.on('zoomstart', markUserInteraction);
		map.on('dragstart', markUserInteraction);
		map.on('rotatestart', markUserInteraction);
		map.on('pitchstart', markUserInteraction);

		onload?.(ev);
	}

	/**
	 * Expose Map instance
	 */
	export function getMap(): Map | null {
		return mapInstance;
	}

	/**
	 * NEW: allow external code to re-enable auto-fitting logic
	 * (e.g. when you switch dataset and want a fresh auto-fit)
	 */
	export function resetAutoFit(): void {
		hasUserInteracted = false;
	}

	/**
	 * Fit to geometry (explicit call – always allowed)
	 */
	export function fitToGeometry(
		geometry: Feature | Geometry | FeatureCollection,
		options: FitBoundsOptions = {}
	): void {
		if (!mapInstance) {
			console.warn('[MapContainer] Cannot fit to geometry: map not initialized');
			return;
		}

		if (!geometry || typeof geometry !== 'object') {
			const error = new Error('Invalid geometry: must be a GeoJSON object');
			console.error('[MapContainer] Error in fitToGeometry:', error);
			return;
		}

		isInternalUpdate = true;
		try {
			const [minX, minY, maxX, maxY] = bbox(geometry);

			mapInstance.fitBounds(
				[
					[minX, minY],
					[maxX, maxY]
				],
				{
					padding: options.padding ?? fitPadding,
					maxZoom: options.maxZoom ?? maxZoom,
					duration: options.duration ?? DEFAULT_FIT_BOUNDS_DURATION
				}
			);

			// keep internal tracking in sync
			lastAppliedGeometry = geometry;
		} catch (error) {
			const err = error instanceof Error ? error : new Error('Unknown error fitting to geometry');
			console.error('[MapContainer] Error in fitToGeometry:', err);
		} finally {
			isInternalUpdate = false;
		}
	}

	/**
	 * Fit to bounds (explicit call – always allowed)
	 */
	export function fitToBounds(
		bounds: [[number, number], [number, number]],
		options: FitBoundsOptions = {}
	): void {
		if (!mapInstance) {
			console.warn('[MapContainer] Cannot fit to bounds: map not initialized');
			return;
		}

		isInternalUpdate = true;
		try {
			mapInstance.fitBounds(bounds, {
				padding: options.padding ?? fitPadding,
				maxZoom: options.maxZoom ?? maxZoom,
				duration: options.duration ?? DEFAULT_FIT_BOUNDS_DURATION
			});

			// keep internal tracking in sync
			lastAppliedBounds = bounds;
		} catch (error) {
			const err = error instanceof Error ? error : new Error('Unknown error fitting to bounds');
			console.error('[MapContainer] Error in fitToBounds:', err);
		} finally {
			isInternalUpdate = false;
		}
	}

	// Reactive effect for bounds prop
	$effect(() => {
		if (!mapInstance) return;
		if (!isMapLoaded) return;
		if (!bounds) return;
		if (isInternalUpdate) return;

		// NEW: once the user has interacted, don't force-fit anymore
		if (hasUserInteracted) return;

		if (boundsEqual(bounds, lastAppliedBounds)) return;

		isInternalUpdate = true;

		requestAnimationFrame(() => {
			requestAnimationFrame(() => {
				try {
					if (mapInstance && !boundsEqual(bounds, lastAppliedBounds)) {
						mapInstance.fitBounds(bounds, {
							padding: fitPadding,
							maxZoom: maxZoom,
							duration: DEFAULT_FIT_BOUNDS_DURATION
						});
						lastAppliedBounds = bounds;
					}
				} catch (error) {
					const err =
						error instanceof Error ? error : new Error('Unknown error fitting to bounds');
					console.error('[MapContainer] Error in bounds effect:', err);
				} finally {
					isInternalUpdate = false;
				}
			});
		});
	});

	// Reactive effect for geometry prop
	$effect(() => {
		if (!mapInstance) return;
		if (!isMapLoaded) return;
		if (!geometry) return;
		if (isInternalUpdate) return;
		if (bounds) return;

		// NEW: once the user has interacted, don't force-fit anymore
		if (hasUserInteracted) return;

		if (geometryEqual(geometry, lastAppliedGeometry)) return;
		if (!isValidGeometry(geometry)) return;

		isInternalUpdate = true;

		requestAnimationFrame(() => {
			requestAnimationFrame(() => {
				try {
					if (mapInstance && !bounds && !geometryEqual(geometry, lastAppliedGeometry)) {
						const [minX, minY, maxX, maxY] = bbox(geometry);

						mapInstance.fitBounds(
							[
								[minX, minY],
								[maxX, maxY]
							],
							{
								padding: fitPadding,
								maxZoom: maxZoom,
								duration: 0
							}
						);
						lastAppliedGeometry = geometry;
					}
				} catch (error) {
					const err =
						error instanceof Error ? error : new Error('Unknown error fitting to geometry');
					console.error('[MapContainer] Error in geometry effect:', err);
				} finally {
					isInternalUpdate = false;
				}
			});
		});
	});
</script>

<div
	{id}
	style:height={typeof height === 'number' ? `${height}px` : height}
	style:position="relative"
	style:width="100%"
    style:background-color="var(--cds-background)"
	role="application"
	aria-label="Interactive map"
>
	<MapLibre
		bind:map={mapInstanceForBinding}
		style={resolvedStyle}
		center={initialCenter}
		zoom={initialZoom}
		{maxZoom}
		{scrollZoom}
		{dragRotate}
		{dragPan}
		{keyboard}
		{doubleClickZoom}
		{touchZoomRotate}
		onload={handleMapLoad}
		{onerror}
		{onmove}
		{...restProps}
	>
		{#if children}
			{@render children()}
		{/if}
	</MapLibre>
</div>

<style>
	div {
		border-radius: 4px;
		overflow: hidden;
        background-color: var(--cds-background);
	}

	:global(.maplibregl-map) {
		width: 100%;
		height: 100%;
        background-color: var(--cds-background);
	}

	:global(.maplibregl-ctrl-attrib) {
		background-color: rgba(255, 255, 255, 0.5);
	}
</style>
