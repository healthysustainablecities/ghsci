<script lang="ts">
	import RegionSelector, { type RegionData } from '$lib/components/region/RegionSelector.svelte';
	import {
		NetworkDataSettings,
		OSMDataSettings,
		POISDataSettings,
		PopulationDataSettings,
		RasterSettings,
		type NetworkData,
		type OSMData,
		type POISData,
		type PopulationData,
		type RasterData
	} from '$lib/components/settings';
	import type { ProjectConfig } from '$lib/utils/projectConfig';
	import { Select, SelectItem, TextInput } from 'carbon-components-svelte';

	let {
		config = $bindable<ProjectConfig>({}),
		onchange
	}: {
		config?: ProjectConfig;
		onchange?: (newConfig: ProjectConfig) => void;
	} = $props();

	function handleOSMChange(newValue: OSMData | undefined): void {
		config = { ...config, osm: newValue };
		onchange?.(config);
	}

	function handlePopulationChange(newValue: PopulationData | undefined): void {
		config = { ...config, population: newValue };
		onchange?.(config);
	}

	function handlePOISChange(newValue: POISData | undefined): void {
		config = { ...config, pois: newValue };
		onchange?.(config);
	}

	function handleNetworkChange(newValue: NetworkData | undefined): void {
		config = { ...config, network: newValue };
		onchange?.(config);
	}

	function handleRasterChange(newValue: RasterData | undefined): void {
		config = { ...config, raster: newValue };
		onchange?.(config);
	}

	// Handle region changes
	function handleRegionChange(newValue: RegionData | undefined): void {
		config = { ...config, region: newValue };
		onchange?.(config);
	}

	function handleCrsChange(newValue: string | undefined): void {
		config = { ...config, crs: newValue };
		onchange?.(config);
	}

	function handleCropModeChange(newValue: 'auto' | 'bbox' | 'exact' | undefined): void {
		config = { ...config, crop_mode: newValue };
		onchange?.(config);
	}
</script>

<div class="settings-sections">
	<div class="settings-section">
		<h2>Region</h2>
		<RegionSelector value={config.region} onchange={handleRegionChange} />
	</div>

	<div class="settings-section">
		<h2>OSM Data</h2>
		<OSMDataSettings value={config.osm} onchange={handleOSMChange} />
	</div>

	<div class="settings-section">
		<h2>Population Data</h2>
		<PopulationDataSettings value={config.population} onchange={handlePopulationChange} />
	</div>

	<div class="settings-section">
		<h2>POIs Data</h2>
		<POISDataSettings value={config.pois} onchange={handlePOISChange} />
	</div>

	<div class="settings-section">
		<h2>Network Data</h2>
		<NetworkDataSettings value={config.network} onchange={handleNetworkChange} />
	</div>

	<div class="settings-section">
		<h2>Raster Settings</h2>
		<RasterSettings value={config.raster} onchange={handleRasterChange} />
	</div>

	<div class="settings-section">
		<h2>Spatial System Settings</h2>
		<div class="spatial-settings">
			<TextInput
				labelText="Project CRS"
				helperText="Coordinate Reference System for all spatial operations (e.g., EPSG:4326)"
				value={config.crs || ''}
				on:input={(e) => {
					const target = e.target as HTMLInputElement;
					handleCrsChange(target.value || undefined);
				}}
				placeholder="EPSG:4326"
			/>
			<Select
				labelText="Crop Mode"
				helperText="Default cropping strategy for boundary operations"
				selected={config.crop_mode || 'auto'}
				on:change={(event: any) => {
					if (event.target.value) {
						const newValue = event.target.value;
						handleCropModeChange(newValue as 'auto' | 'bbox' | 'exact');
					}
				}}
			>
				<SelectItem value="auto" text="Auto" />
				<SelectItem value="bbox" text="BBox" />
				<SelectItem value="exact" text="Exact" />
			</Select>
		</div>
	</div>
</div>

<style>
	.settings-sections {
		display: flex;
		flex-direction: column;
		gap: 2rem;
        color: white;
	}

	.settings-section {
		padding: 1.5rem;
		background: var(--cds-layer-01, #161616);
		border-radius: 4px;
		border: 1px solid var(--cds-border-subtle-01, #393939);
	}

	.settings-section h2 {
		margin: 0 0 1.5rem 0;
		font-size: 1.125rem;
		font-weight: 600;
		color: var(--cds-text-primary, #f4f4f4);
	}

	.spatial-settings {
		display: flex;
		flex-direction: column;
		gap: 1rem;
	}
</style>
