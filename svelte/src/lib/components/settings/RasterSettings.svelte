<script lang="ts">
	import { NumberInput, Select, SelectItem } from 'carbon-components-svelte';

	// Raster data type
	export interface RasterData {
		cell_size_m?: number; // default: 100, min: 1
		origin?: 'corner' | 'center'; // default: 'corner'
	}

	// Props
	let {
		value = $bindable<RasterData | undefined>(),
		onchange
	}: {
		value?: RasterData | undefined;
		onchange?: (newValue: RasterData | undefined) => void;
	} = $props();

	// Local state
	let cellSize = $state<number>(value?.cell_size_m || 100);
	let origin = $state<'corner' | 'center'>(value?.origin || 'corner');

	// Handle cell size change
	function handleCellSizeChange(newSize: number | null) {
		if (newSize !== null && newSize >= 1) {
			cellSize = newSize;
			onchange?.({
				...value,
				cell_size_m: newSize
			});
		}
	}

	// Handle origin change
	function handleOriginChange(newOrigin: 'corner' | 'center') {
		origin = newOrigin;
		onchange?.({
			...value,
			origin: newOrigin
		});
	}

	// Sync cellSize with value.cell_size_m
	$effect(() => {
		if (value?.cell_size_m !== undefined) {
			cellSize = value.cell_size_m;
		}
	});

	// Sync origin with value.origin
	$effect(() => {
		if (value?.origin) {
			origin = value.origin;
		}
	});
</script>

<div class="settings-container">
	<NumberInput
		label="Cell Size (meters)"
		bind:value={cellSize}
		min={1}
		step={1}
		helperText="Raster cell resolution for spatial analysis"
		on:change={(event: any) => {
			if (event && event.target) {
				const newValue = event.target.value;
				handleCellSizeChange(newValue);
			}
		}}
	/>
	<Select
		labelText="Cell Origin"
		bind:selected={origin}
		on:change={(event: any) => {
			if (event && event.target) {
				const newValue = event.target.value;
				handleOriginChange(newValue);
			}
		}}
	>
		<SelectItem value="corner" text="Corner" />
		<SelectItem value="center" text="Center" />
	</Select>
</div>
