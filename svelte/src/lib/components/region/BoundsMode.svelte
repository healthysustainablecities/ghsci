<script lang="ts">
	import { NumberInput, Select, SelectItem } from 'carbon-components-svelte';
	import { onMount } from 'svelte';
	import type { RegionData } from './RegionSelector.svelte';

	// Props
	let {
		value,
		onchange
	}: {
		value?: RegionData | undefined;
		onchange?: (newValue: RegionData | undefined) => void;
	} = $props();

	onMount(() => {
		if (value && value.type === 'bounds' && value.bounds) {
			minX = value.bounds[0];
			minY = value.bounds[1];
			maxX = value.bounds[2];
			maxY = value.bounds[3];

			onchange?.({
				...(value || {}),
				geometry: {
					type: 'Polygon',
					coordinates: [
						[
							[minX, minY],
							[maxX, minY],
							[maxX, maxY],
							[minX, maxY],
							[minX, minY]
						]
					]
				}
			});
		}
	});

	// Local state for bounds inputs
	// Initialize from value if it's a bounds variant, otherwise use defaults
	const bounds = value?.type === 'bounds' ? value.bounds : undefined;
	let minX = $state<number | undefined>(bounds?.[0]);
	let minY = $state<number | undefined>(bounds?.[1]);
	let maxX = $state<number | undefined>(bounds?.[2]);
	let maxY = $state<number | undefined>(bounds?.[3]);

	let crs = $state<string>(value?.crs || 'EPSG:4326');

	// Validation state
	let validationError = $state<string | null>(null);

	// Common CRS options
	const crsOptions = [
		{ value: 'EPSG:4326', label: 'EPSG:4326 (WGS 84 - Lat/Lon)' },
		{ value: 'EPSG:3857', label: 'EPSG:3857 (Web Mercator)' },
		{ value: 'EPSG:32633', label: 'EPSG:32633 (UTM Zone 33N)' },
		{ value: 'EPSG:32634', label: 'EPSG:32634 (UTM Zone 34N)' }
	];

	// Validate bounds
	function validateBounds(): boolean {
		if (minX === undefined || minY === undefined || maxX === undefined || maxY === undefined) {
			validationError = 'All coordinates must be filled';
			return false;
		}

		if (minX >= maxX) {
			validationError = 'Min X must be less than Max X';
			return false;
		}

		if (minY >= maxY) {
			validationError = 'Min Y must be less than Max Y';
			return false;
		}

		// Additional validation for EPSG:4326 (lat/lon range)
		if (crs === 'EPSG:4326') {
			if (minX < -180 || maxX > 180) {
				validationError = 'Longitude must be between -180 and 180';
				return false;
			}
			if (minY < -90 || maxY > 90) {
				validationError = 'Latitude must be between -90 and 90';
				return false;
			}
		}

		validationError = null;
		return true;
	}

	// Sync state from value prop when it changes externally
	// $effect(() => {
	// 	if (value && value.type === 'bounds' && value.bounds) {
	// 		// Only update if values are actually different to prevent unnecessary updates
	// 		if (minX !== value.bounds[0] || minY !== value.bounds[1] ||
	// 			maxX !== value.bounds[2] || maxY !== value.bounds[3]) {
	// 			minX = value.bounds[0];
	// 			minY = value.bounds[1];
	// 			maxX = value.bounds[2];
	// 			maxY = value.bounds[3];
	// 		}
	// 		if (value.crs && crs !== value.crs) {
	// 			crs = value.crs;
	// 		}
	// 	}
	// });

	// Validate and emit changes when bounds or CRS change
	$effect(() => {
		if (minX !== undefined && minY !== undefined && maxX !== undefined && maxY !== undefined) {
			if (validateBounds()) {
				// Check if the value actually changed before calling onchange
				const newBounds: [number, number, number, number] = [minX, minY, maxX, maxY];
				const boundsChanged =
					!value?.bounds ||
					value.bounds[0] !== newBounds[0] ||
					value.bounds[1] !== newBounds[1] ||
					value.bounds[2] !== newBounds[2] ||
					value.bounds[3] !== newBounds[3];
				const crsChanged = crs !== value?.crs;

				if (boundsChanged || crsChanged) {
					const updatedValue: RegionData = {
						...(value || {}),
						type: 'bounds',
						bounds: newBounds,
						geometry: {
							type: 'Polygon',
							coordinates: [
								[
									[minX, minY],
									[maxX, minY],
									[maxX, maxY],
									[minX, maxY],
									[minX, minY]
								]
							]
						},
						crs: crs
					};
					onchange?.(updatedValue);
				}
			}
		}
	});
</script>

<div class="bounds-mode">
	<div class="crs-selector">
		<Select
			labelText="Coordinate Reference System"
			bind:selected={crs}
			on:change={(e: CustomEvent<{ selectedItem?: { value: string } }>) => {
				const newCrs = e.detail.selectedItem?.value || crs;
				// CRS change will be handled by the validation effect
				// No need to manually call onchange here
			}}
		>
			{#each crsOptions as option (option.value)}
				<SelectItem value={option.value} text={option.label} />
			{/each}
		</Select>
	</div>

	<div class="bounds-grid">
		<div class="bounds-row">
			<NumberInput
				label="Min X (West/Left)"
				bind:value={minX}
				placeholder="e.g., -180"
				step={0.0001}
				invalid={validationError !== null}
			/>
			<NumberInput
				label="Min Y (South/Bottom)"
				bind:value={minY}
				placeholder="e.g., -90"
				step={0.0001}
				invalid={validationError !== null}
			/>
		</div>

		<div class="bounds-row">
			<NumberInput
				label="Max X (East/Right)"
				bind:value={maxX}
				placeholder="e.g., 180"
				step={0.0001}
				invalid={validationError !== null}
			/>
			<NumberInput
				label="Max Y (North/Top)"
				bind:value={maxY}
				placeholder="e.g., 90"
				step={0.0001}
				invalid={validationError !== null}
			/>
		</div>
	</div>

	{#if validationError}
		<div class="validation-error" role="alert">
			{validationError}
		</div>
	{/if}

	<div class="helper-text">
		{#if crs === 'EPSG:4326'}
			Enter coordinates in decimal degrees (longitude: -180 to 180, latitude: -90 to 90)
		{:else}
			Enter coordinates in the selected coordinate reference system
		{/if}
	</div>

	{#if minX !== undefined && minY !== undefined && maxX !== undefined && maxY}
		<div>
			<strong>Selected bounds:</strong>
			<div class="bounds-info">
				<div class="bounds-coords">
					<span class="coord-label">Min X:</span>
					{minX?.toFixed(6)}
					<span class="coord-label">Min Y:</span>
					{minY?.toFixed(6)}
					<span class="coord-label">Max X:</span>
					{maxX?.toFixed(6)}
					<span class="coord-label">Max Y:</span>
					{maxY?.toFixed(6)}
				</div>
				<div class="bounds-crs">
					<strong>CRS:</strong>
					{crs}
				</div>
			</div>
		</div>
	{/if}
</div>

<style>
	.bounds-mode {
		display: flex;
		flex-direction: column;
		gap: 1rem;
	}

	.crs-selector {
		margin-bottom: 0.5rem;
	}

	.bounds-grid {
		display: flex;
		flex-direction: column;
		gap: 1rem;
	}

	.bounds-row {
		display: grid;
		grid-template-columns: 1fr 1fr;
		gap: 1rem;
	}

	.validation-error {
		padding: 0.75rem;
		background-color: var(--cds-support-error, #da1e28);
		color: var(--cds-text-on-color, #ffffff);
		border-radius: 0.25rem;
		font-size: 0.875rem;
	}

	.helper-text {
		font-size: 0.875rem;
		color: var(--cds-text-secondary, #6f6f6f);
		font-style: italic;
	}

	.bounds-info {
		margin-top: 0.5rem;
		display: flex;
		flex-direction: column;
		gap: 0.5rem;
	}

	.bounds-coords {
		display: grid;
		grid-template-columns: repeat(4, 1fr);
		gap: 0.5rem;
		font-size: 0.8125rem;
	}

	.coord-label {
		font-weight: 600;
		color: var(--cds-text-secondary, #6f6f6f);
		margin-right: 0.25rem;
	}

	.bounds-crs {
		font-size: 0.8125rem;
		color: var(--cds-text-secondary, #6f6f6f);
	}
</style>
