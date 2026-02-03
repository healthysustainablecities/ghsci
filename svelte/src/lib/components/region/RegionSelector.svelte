<script lang="ts">
	import { FillLayer, GeoJSONSource, MapContainer } from '$lib/components/mapping';
	import { FormGroup, RadioButton, RadioButtonGroup } from 'carbon-components-svelte';
	import BoundsMode from './BoundsMode.svelte';
	import PlaceNameMode from './PlaceNameMode.svelte';
	import PolygonFileMode from './PolygonFileMode.svelte';

	// Region data type
	export interface RegionData {
		type: 'place' | 'bounds' | 'file';
		name?: string;
		crs?: string;
		place?: string;
		bounds?: [number, number, number, number];
		file?: string; // Changed from file?: File | string - only serializable data
		geometry?: any;
	}

	// Props
	let {
		value,
		onchange,
		showMap = true,
		mapHeight = 400
	}: {
		value?: RegionData | undefined;
		onchange?: (newValue: RegionData | undefined) => void;
		showMap?: boolean;
		mapHeight?: number;
	} = $props();

	// Local state
	let selectedType = $state<'place' | 'bounds' | 'file'>('bounds');
	let mapContainerRef: any = $state(undefined);
	let currentGeometry = $state<any | undefined>(undefined);

	$effect(() => {
		const nextType = value?.type || 'bounds';
		if (selectedType !== nextType) {
			selectedType = nextType;
		}
	});

	// Handle mode switch
	function handleModeChange(event: CustomEvent<string | number>) {
		const types: Array<'place' | 'bounds' | 'file'> = ['place', 'bounds', 'file'];
		const index = typeof event.detail === 'number' ? event.detail : parseInt(event.detail, 10);
		const newType = types[index];

		if (newType) {
			selectedType = newType;
			currentGeometry = undefined;
			onchange?.({
				...(value || {}),
				type: newType,
				geometry: undefined
			});
		}
	}

	// Handle changes from child components
	// These handlers intercept changes, update local state, and then notify parent
	function handlePlaceChange(newValue: RegionData | undefined) {
		if (newValue) {
			// Ensure type matches selected mode
			const updatedValue: RegionData = {
				...newValue,
				type: 'place'
			};
			// Update local geometry state for map display
			currentGeometry = updatedValue.geometry;
			onchange?.(updatedValue);
		} else {
			currentGeometry = undefined;
			onchange?.(undefined);
		}
	}

	function handleBoundsChange(newValue: RegionData | undefined) {
		if (newValue) {
			const updatedValue: RegionData = {
				...newValue,
				type: 'bounds'
			};
			currentGeometry = updatedValue.geometry;
			onchange?.(updatedValue);
		} else {
			currentGeometry = undefined;
			onchange?.(undefined);
		}
	}

	function handleFileChange(newValue: RegionData | undefined) {
		if (newValue) {
			const updatedValue: RegionData = {
				...newValue,
				type: 'file'
			};
			currentGeometry = updatedValue.geometry;
			onchange?.(updatedValue);
		} else {
			currentGeometry = undefined;
			onchange?.(undefined);
		}
	}

	// Helper function to validate GeoJSON geometry
	function isValidGeometry(geom: any): boolean {
		if (!geom || typeof geom !== 'object') {
			return false;
		}
		// Check if it's a valid GeoJSON Geometry object
		if (geom.type && geom.coordinates) {
			// Basic validation - check for required GeoJSON structure
			return typeof geom.type === 'string' && Array.isArray(geom.coordinates);
		}
		// Check if it's a Feature
		if (geom.type === 'Feature' && geom.geometry) {
			return isValidGeometry(geom.geometry);
		}
		// Check if it's a FeatureCollection
		if (geom.type === 'FeatureCollection' && Array.isArray(geom.features)) {
			return geom.features.length > 0 && geom.features.every((f: any) => isValidGeometry(f));
		}
		return false;
	}

    $effect(() => {
        if (value?.type && (value.type === 'place' || value.type === 'bounds' || value.type === 'file')) {
            selectedType = value.type;
        }
    });

	// Load initial geometry from value prop
	$effect(() => {
		if (value?.geometry && isValidGeometry(value.geometry)) {
			currentGeometry = value.geometry;
		}
	});

	// Auto-fit map when geometry changes
	$effect(() => {
		if (!currentGeometry || !mapContainerRef || !showMap) {
			return;
		}

		// Validate geometry before using it
		if (!isValidGeometry(currentGeometry)) {
			return;
		}

		requestAnimationFrame(() => {
			requestAnimationFrame(() => {
				try {
					if (mapContainerRef && currentGeometry) {
						mapContainerRef.fitToGeometry(currentGeometry, {
							padding: 40,
							duration: 100
						});
					}
				} catch (error) {
					console.warn('[RegionSelector] Error fitting to geometry:', error);
				}
			});
		});
	});
</script>

<div class="region-selector">
	<FormGroup>
		<RadioButtonGroup
			legendText="Selection Method"
			selected={selectedType === 'place' ? 0 : selectedType === 'bounds' ? 1 : 2}
			on:change={handleModeChange}
		>
			<RadioButton labelText="Place" value={0} />
			<RadioButton labelText="Bounding Box" value={1} />
			<RadioButton labelText="Polygon File" value={2} />
		</RadioButtonGroup>
	</FormGroup>

	<div>
		{#if selectedType === 'place'}
			<PlaceNameMode {value} onchange={handlePlaceChange} />
		{:else if selectedType === 'bounds'}
			<BoundsMode {value} onchange={handleBoundsChange} />
		{:else if selectedType === 'file'}
			<PolygonFileMode {value} onchange={handleFileChange} />
		{/if}
	</div>

	{#if showMap}
		<div>
			<MapContainer
				bind:this={mapContainerRef}
				height={mapHeight}
				initialCenter={[0, 20]}
				initialZoom={2}
				scrollZoom={false}
				dragRotate={false}
				dragPan={false}
				keyboard={false}
				doubleClickZoom={false}
				touchZoomRotate={false}
			>
				{#if currentGeometry && isValidGeometry(currentGeometry)}
					<GeoJSONSource id="region-source" data={currentGeometry}>
						<FillLayer
							id="region-fill"
							paint={{
								'fill-color': 'lightBlue',
								'fill-opacity': 0.3
							}}
						/>
					</GeoJSONSource>
				{/if}
			</MapContainer>
		</div>
	{/if}
</div>
