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

	// Population data type
	export interface PopulationData {
		type: 'service' | 'file';
		service_url?: 'ghspop';
		year?: number; // 1970-2020, present in both modes
		resolution?: '3ss' | '30ss'; // Present in both modes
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
		value = $bindable<PopulationData | undefined>(),
		onchange
	}: {
		value?: PopulationData | undefined;
		onchange?: (newValue: PopulationData | undefined) => void;
	} = $props();

	// Local state
	let selectedType = $state<'service' | 'file'>(value?.type || 'service');
	let serviceUrl = $state<'ghspop'>('ghspop');
	let year = $state<number>(value?.year || 2020);
	let resolution = $state<'3ss' | '30ss'>(value?.resolution || '3ss');
	let selectedFile = $state<File | null>(null);
	let fileName = $state<string | null>(null);
	let fileError = $state<string | null>(null);

	// Handle mode switch
	function handleModeChange(event: CustomEvent<string | number>) {
		const types: Array<'service' | 'file'> = ['file', 'service'];
		const index = typeof event.detail === 'number' ? event.detail : parseInt(event.detail, 10);
		const newType = types[index];

		selectedType = newType;

		// Always call onchange with a proper object, even if value is undefined
		onchange?.({
			...(value || {}),
			type: newType
		});
	}

	// Handle service mode changes
	function handleServiceChange() {
		// Always call onchange with a proper object, even if value is undefined
		onchange?.({
			...(value || {}),
			type: value?.type || selectedType,
			service_url: serviceUrl
		});
	}

	// Handle year change
	function handleYearChange(newYear: number | null) {
		if (newYear !== null && newYear >= 1970 && newYear <= 2020) {
			// Update local state
			year = newYear;

			// Always call onchange with a proper object, even if value is undefined
			onchange?.({
				...(value || {}),
				type: value?.type || selectedType,
				year: newYear
			});
		}
	}

	// Handle resolution change
	function handleResolutionChange(newResolution: '3ss' | '30ss') {
		// Update local state
		resolution = newResolution;

		// Always call onchange with a proper object, even if value is undefined
		onchange?.({
			...(value || {}),
			type: value?.type || selectedType,
			resolution: resolution
		});
	}

	// Handle file mode changes
	function handleFileChange(file: File | null, uploadedPath?: string) {
		fileError = null;
		selectedFile = file;

		if (file) {
			// Validate file type
			const fileNameLower = file.name.toLowerCase();
			if (!fileNameLower.endsWith('.tif') && !fileNameLower.endsWith('.tiff')) {
				fileError = 'Invalid file type. Accepted: .tif, .tiff';
				selectedFile = null;
				fileName = null;
				return;
			}
		}

		// Use uploadedPath if provided (from API), otherwise use file.name
		fileName = uploadedPath || (file ? file.name : null);

		if (fileName && value) {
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

	// Sync year with value.year
	$effect(() => {
		if (value?.year !== undefined) {
			year = value.year;
		}
	});

	// Sync resolution with value.resolution
	$effect(() => {
		if (value?.resolution) {
			resolution = value.resolution;
		}
	});

	// Load initial file name from value
	$effect(() => {
		if (value?.type === 'file' && value?.file) {
			fileName = value.file;
		} else if (value?.type !== 'file') {
			fileName = null;
			selectedFile = null;
		}
	});
</script>

<div class="settings-container">
	<FormGroup>
		<RadioButtonGroup
			legendText="Population Data Source"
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
				accept={['.tif', '.tiff']}
				labelDescription="Upload a custom population density raster (GeoTIFF format)"
				maxSize={500 * 1024 * 1024}
				onfilechange={handleFileChange}
				onerror={handleFileError}
				autoUpload={true}
				kind="population"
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
					<strong>Population Raster File:</strong>
					{fileName}
				</div>
			{/if}
		{:else if selectedType === 'service'}
			<div class="service-options">
				<Select
					labelText="Service URL"
					bind:selected={serviceUrl}
					disabled
					on:change={handleServiceChange}
				>
					<SelectItem value="ghspop" text="GHSPOP" />
				</Select>
				<NumberInput
					label="Year"
					bind:value={year}
					min={1970}
					max={2020}
					step={1}
					helperText="Reference year for GHSPOP population data"
					on:change={(event: any) => {
						if (event.target.value) {
							const newValue = event.target.value;
							handleYearChange(newValue);
						}
					}}
				/>
				<Select
					labelText="Resolution"
					bind:selected={resolution}
					on:change={(event: any) => {
						if (event && event.target) {
							const newValue = event.target.value;
							handleResolutionChange(newValue);
						}
					}}
				>
					<SelectItem value="3ss" text="3 arc-seconds (~100m)" />
					<SelectItem value="30ss" text="30 arc-seconds (~1km)" />
				</Select>
			</div>
		{/if}
	</div>
</div>
