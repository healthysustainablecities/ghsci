<script lang="ts">
	import { FileUploader } from '$lib/components/common';
	import { appState } from '$lib/state/app';
	import { FormGroup, RadioButton, RadioButtonGroup } from 'carbon-components-svelte';
	import OSMTagsEditor from '../osm/OSMTagsEditor.svelte';

	// POIS data type
	export interface POISData {
		type: 'custom' | 'file';
		custom_url?: 'default' | 'osm';
		file?: string; // Filename as string, not File object
		tags?: Record<string, any>; // OSM tags for custom mode
	}

	// Props
	let {
		value = $bindable<POISData | undefined>(),
		onchange
	}: {
		value?: POISData | undefined;
		onchange?: (newValue: POISData | undefined) => void;
	} = $props();

	let currentProject = $state<string | null>(null);
	$effect(() => {
		const unsubscribe = appState.subscribe((s) => {
			currentProject = s.activeProject;
		});
		return unsubscribe;
	});

	// Local state
	let osmTags = $state<Record<string, any>>(
		value?.type === 'custom' && value?.tags ? { ...value.tags } : {}
	);
	let selectedType = $state<'file' | 'custom'>(value?.type || 'file');
	let customUrl = $state<'default' | 'osm'>(value?.custom_url || 'default');
	let selectedFile = $state<File | null>(null);
	let fileName = $state<string | null>(null);
	let fileError = $state<string | null>(null);

	// Handle mode switch
	function handleModeChange(event: CustomEvent<string | number>) {
		const types: Array<'file' | 'custom'> = ['file', 'custom'];
		const index = typeof event.detail === 'number' ? event.detail : parseInt(event.detail, 10);
		const newType = types[index];

		selectedType = newType;

		onchange?.({
			...value,
			type: newType
		});
	}



	// Handle file mode changes
	function handleFileChange(file: File | null, uploadedPath?: string) {
		fileError = null;
		selectedFile = file;

		if (file) {
			// Validate file type
			const fileNameLower = file.name.toLowerCase();
			if (!fileNameLower.endsWith('.csv')) {
				fileError = 'Invalid file type. Accepted: .csv';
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

	// Sync customUrl with value.custom_url
	$effect(() => {
		if (value?.custom_url) {
			customUrl = value.custom_url;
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

	// Sync value.tags → osmTags (Load from Model)
	$effect(() => {
		if (value?.type === 'custom') {
			osmTags = value.tags ? { ...value.tags } : {};
		}
	});

</script>

<div class="settings-container">
	<FormGroup>
		<RadioButtonGroup
			legendText="POIS Data Source"
			selected={selectedType === 'file' ? 0 : 1}
			on:change={handleModeChange}
		>
			<RadioButton labelText="File" value={0} />
			<RadioButton labelText="Custom" value={1} />
		</RadioButtonGroup>
	</FormGroup>

	<div>
		{#if selectedType === 'file'}
			<FileUploader
				accept={['.csv']}
				labelDescription="Upload a CSV file defining Points of Interest categories and tags"
				maxSize={10 * 1024 * 1024}
				onfilechange={handleFileChange}
				onerror={handleFileError}
				autoUpload={true}
				kind="pois"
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
					<strong>POI Definition File:</strong>
					{fileName}
				</div>
			{/if}
		{:else if selectedType === 'custom'}
			<OSMTagsEditor
				value={osmTags}
				onchange={(tags) => {
					osmTags = tags;
					// Update value prop and notify parent
					if (value) {
						const newValue: POISData = {
							...(value || {}),
							type: 'custom',
							tags: tags
						};
						value = newValue;
						onchange?.(newValue);
					}
				}}
			/>
		{/if}
	</div>
</div>
