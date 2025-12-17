<script lang="ts">
	import { FileUploader } from '$lib/components/common';
	import { appState } from '$lib/state/app';
	import {
		FormGroup,
		NumberInput,
		RadioButton,
		RadioButtonGroup,
		Select,
		SelectItem
	} from 'carbon-components-svelte';

	// Network data type
	export interface NetworkData {
		type: 'service' | 'file';
		service_url?: 'osmnx';
		network_type?: 'walk' | 'bike' | 'drive'; // Present in both modes, default: 'walk'
		walk_speed_kmh?: number; // Present in both modes, default: 5.0, min: >0
		max_travel_time_min?: number; // Present in both modes, default: 15, min: 1, max: 180
		max_distance_m?: number; // Present in both modes, default: 50, min: 10
		file?: string; // Filename as string, not File object
	}

	let currentProject = $state<string | null>(null);
	$effect(() => {
		const unsubscribe = appState.subscribe((s) => {
			currentProject = s.activeProject;
		});
		return unsubscribe;
	});

	// Props
	let {
		value,
		onchange
	}: {
		value?: NetworkData | undefined;
		onchange?: (newValue: NetworkData | undefined) => void;
	} = $props();

	// Local state
	let selectedType = $state<'service' | 'file'>(value?.type || 'service');
	let serviceUrl = $state<'osmnx'>(value?.service_url || 'osmnx');
	let networkType = $state<'walk' | 'bike' | 'drive'>(value?.network_type || 'walk');
	let walkSpeed = $state<number>(value?.walk_speed_kmh || 5.0);
	let maxTravelTime = $state<number>(value?.max_travel_time_min || 15);
	let maxDistance = $state<number>(value?.max_distance_m || 50);
	let selectedFile = $state<File | null>(null);
	let fileName = $state<string | undefined>(undefined);
	let fileError = $state<string | null>(null);

	// Handle mode switch
	function handleModeChange(event: CustomEvent<string | number>) {
		const types: Array<'service' | 'file'> = ['file', 'service'];
		const index = typeof event.detail === 'number' ? event.detail : parseInt(event.detail, 10);
		const newType = types[index];

		selectedType = newType;

		onchange?.({
			...value,
			type: newType
		});
	}

	// Handle service mode changes
	function handleServiceChange(newUrl: 'osmnx') {
		serviceUrl = newUrl;

		if (value) {
			onchange?.({
				...value,
				service_url: newUrl
			});
		}
	}

	// Handle network type change
	function handleNetworkTypeChange(newType: 'walk' | 'bike' | 'drive') {
		networkType = newType;
		if (value) {
			onchange?.({
				...value,
				network_type: newType
			});
		}
	}

	// Handle walk speed change
	function handleWalkSpeedChange(newSpeed: number) {
		walkSpeed = newSpeed;
		if (value) {
			onchange?.({
				...value,
				walk_speed_kmh: newSpeed
			});
		}
	}

	// Handle max travel time change
	function handleMaxTravelTimeChange(newTime: number) {
		if (value) {
			onchange?.({
				...value,
				max_travel_time_min: newTime
			});
		}
	}

	// Handle max distance change
	function handleMaxDistanceChange(newDistance: number) {
		maxDistance = newDistance;
		if (value) {
			onchange?.({
				...value,
				max_distance_m: newDistance
			});
		}
	}

	// Handle file mode changes
	function handleFileChange(file: File | null, uploadedPath?: string) {
		fileError = null;
		selectedFile = file;

		// Use uploadedPath if provided (from API), otherwise use file.name
		fileName = uploadedPath || (file ? file.name : undefined);

		if (value && fileName) {
			onchange?.({
				...value,
				file: fileName
			});
		}
	}

	function handleFileError(error: string) {
		fileError = error;
	}

	// Sync selectedType with value.type
	$effect(() => {
		if (value?.type) {
			selectedType = value.type;
		}
	});

	// Sync serviceUrl with value.service_url
	$effect(() => {
		if (value?.service_url) {
			serviceUrl = value.service_url;
		}
	});

	// Sync networkType with value.network_type
	$effect(() => {
		if (value?.network_type) {
			networkType = value.network_type;
		}
	});

	// Sync walkSpeed with value.walk_speed_kmh
	$effect(() => {
		if (value?.walk_speed_kmh !== undefined) {
			walkSpeed = value.walk_speed_kmh;
		}
	});

	// Sync maxTravelTime with value.max_travel_time_min
	$effect(() => {
		if (value?.max_travel_time_min !== undefined) {
			maxTravelTime = value.max_travel_time_min;
		}
	});

	// Sync maxDistance with value.max_distance_m
	$effect(() => {
		if (value?.max_distance_m !== undefined) {
			maxDistance = value.max_distance_m;
		}
	});

	// Load initial file name from value
	$effect(() => {
		if (value?.type === 'file' && value?.file) {
			fileName = value.file;
		} else if (value?.type !== 'file') {
			fileName = undefined;
			selectedFile = null;
		}
	});
</script>

<div class="settings-container">
	<FormGroup>
		<RadioButtonGroup
			legendText="Network Data Source"
			selected={selectedType === 'file' ? 0 : 1}
			on:change={handleModeChange}
		>
			<RadioButton labelText="File" value={0} />
			<RadioButton labelText="Service" value={1} />
		</RadioButtonGroup>
	</FormGroup>

	<div>
		{#if selectedType === 'file'}
			<FileUploader
				accept={['.graphml']}
				labelDescription="Upload a network file (GraphML format)"
				maxSize={100 * 1024 * 1024}
				onfilechange={handleFileChange}
				onerror={handleFileError}
				autoUpload={true}
				kind="network"
				projectName={currentProject || undefined}
			/>
			{#if fileError}
				<div class="error-message" role="alert">
					<strong>Error:</strong>
					{fileError}
				</div>
			{/if}
			{#if fileName && !fileError}
				<div class="selected-file">
					<strong>Network File:</strong>
					{fileName}
				</div>
			{/if}
		{:else if selectedType === 'service'}
			<div class="service-options">
				<Select
					labelText="Service URL"
					bind:selected={serviceUrl}
					on:change={(event: any) => {
						if (event && event.target) {
							const newValue = event.target.value;
							handleServiceChange(newValue);
						}
					}}
				>
					<SelectItem value="osmnx" text="OSMnx" />
				</Select>
				<Select
					labelText="Network Type"
					bind:selected={networkType}
					on:change={(event: any) => {
						if (event && event.target) {
							const newValue = event.target.value;
							handleNetworkTypeChange(newValue);
						}
					}}
				>
					<SelectItem value="walk" text="Walking" />
					<SelectItem value="bike" text="Bicycle" />
					<SelectItem value="drive" text="Driving" />
				</Select>
				<NumberInput
					label="Walking Speed (km/h)"
					bind:value={walkSpeed}
					min={0.1}
					step={0.1}
					helperText="Average walking speed for time-based calculations"
					on:change={(event: any) => {
						if (event && event.target) {
							const newValue = event.target.value;
							handleWalkSpeedChange(newValue);
						}
					}}
				/>
				<NumberInput
					label="Max Travel Time (minutes)"
					bind:value={maxTravelTime}
					min={1}
					max={180}
					step={1}
					helperText="Maximum travel time threshold for accessibility analysis"
					on:change={(event: any) => {
						if (event && event.target) {
							const newValue = event.target.value;
							handleMaxTravelTimeChange(newValue);
						}
					}}
				/>
				<NumberInput
					label="Max Distance (meters)"
					bind:value={maxDistance}
					min={10}
					step={10}
					helperText="Optional maximum distance limit for analysis"
					on:change={(event: any) => {
						if (event && event.target) {
							const newValue = event.target.value;
							handleMaxDistanceChange(newValue);
						}
					}}
				/>
			</div>
		{/if}
	</div>
</div>
