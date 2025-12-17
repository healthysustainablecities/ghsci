<script lang="ts">
	import { FileUploader } from '$lib/components/common';
	import { appState } from '$lib/state/app';
	import {
		FormGroup,
		RadioButton,
		RadioButtonGroup,
		Select,
		SelectItem
	} from 'carbon-components-svelte';

	const maxSize = 500 * 1024 * 1024;

	// OSM data type
	export interface OSMData {
		type: 'service' | 'file';
		service_url?: 'overpass' | 'osmnx';
		file?: string;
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
		value?: OSMData | undefined;
		onchange?: (newValue: OSMData | undefined) => void;
	} = $props();

	// Local state
	let selectedType = $state<'service' | 'file'>(value?.type || 'service');
	let serviceUrl = $state<'overpass' | 'osmnx'>(value?.service_url || 'overpass');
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
	function handleServiceChange(newUrl: 'overpass' | 'osmnx') {
		serviceUrl = newUrl;

		if (value) {
			onchange?.({
				...value,
				service_url: newUrl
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

	// Load initial file name from value
	$effect(() => {
		if (value?.type === 'file' && value?.file) {
			fileName = value.file;
		} else if (value?.type !== 'file') {
			fileName = undefined;
			selectedFile = null;
		}
	});

    $effect(() => {
		if (!value) {
			onchange?.({
				type: 'service',
				service_url: 'overpass'
			});
		}
	});
</script>

<div class="settings-container">
	<FormGroup>
		<RadioButtonGroup
			legendText="OSM Data Source"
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
				accept={['.pbf', '.osm.pbf']}
				labelDescription="Drop OSM extract file here or click to select"
				{maxSize}
				kind="osm"
				projectName={currentProject || undefined}
				onfilechange={handleFileChange}
				onerror={handleFileError}
				autoUpload={true}
			/>
			{#if fileError}
				<div class="error-message" role="alert">
					<strong>Error:</strong>
					{fileError}
				</div>
			{/if}
			{#if fileName && !fileError}
				<div class="selected-file">
					<strong>File selected:</strong>
					{fileName}
				</div>
			{/if}
		{:else if selectedType === 'service'}
			<div class="service-options">
				<Select
					labelText="Service URL"
					bind:selected={serviceUrl}
					on:change={(e) => {
						const event = e as CustomEvent<{ selectedItem?: { value: 'osmnx' | 'overpass' } }>;
						if (event.detail?.selectedItem?.value) {
							handleServiceChange(event.detail.selectedItem.value);
						}
					}}
				>
					<SelectItem value="osmnx" text="OSMnx" />
					<SelectItem value="overpass" text="Overpass" />
				</Select>
			</div>
		{/if}
	</div>
</div>
