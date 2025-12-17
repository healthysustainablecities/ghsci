<script lang="ts">
	import { FileUploader } from '$lib/components/common';
	import { fetchVectorFileByPath } from '$lib/services/vectors';
	import { appState } from '$lib/state/app';
	import { extractCRS } from '$lib/utils/geojson';
	import type { RegionData } from './RegionSelector.svelte';

	// Props
	let {
		value,
		onchange
	}: {
		value?: RegionData | undefined;
		onchange?: (newValue: RegionData | undefined) => void;
	} = $props();

	// Error state
	let parseError = $state<string | null>(null);

	// Local state for file path - initialized from value prop
	let selectedFile = $state<string | null>(value?.type === 'file' ? value.file || null : null);

	// Get project name from appState
	let currentProject = $state<string | null>(null);
	$effect(() => {
		const unsubscribe = appState.subscribe((s) => {
			currentProject = s.activeProject;
		});
		return unsubscribe;
	});

	// Sync local state when value changes (if it's a file variant)
	$effect(() => {
		if (value && value.type === 'file' && value.file) {
			// Only update if value actually changed
			if (selectedFile !== value.file) {
				selectedFile = value.file;
			}
		} else if (value?.type !== 'file') {
			// Clear selectedFile if type is not 'file'
			selectedFile = null;
		}
	});

	const shouldFetchFile = $derived(
		value?.type === 'file' &&
			selectedFile &&
			typeof selectedFile === 'string' &&
			selectedFile.trim() !== ''
	);

	// Handle file upload
	async function handleFileChange(file: File | null, uploadedPath?: string) {
		parseError = null;
		if (!file) return;

		// If uploadedPath is provided (from API), use it directly
		if (uploadedPath) {
			// uploadedPath is like "data/regions/filename.geojson"
			// Update local state first
			selectedFile = uploadedPath;
			// Then notify parent
			const updatedValue: RegionData = {
				...(value || {}),
				type: 'file',
				file: uploadedPath
				// geometry will be loaded by existing effect that fetches from server
			};
			onchange?.(updatedValue);
			return;
		}
	}

	function handleFileError(error: string) {
		parseError = error;
	}

	// Fetch geometry from server when file path changes
	$effect(() => {
		// Track selectedFile directly - effect will re-run when it changes
		const filePath = selectedFile;

		// Early return if no file path
		if (!filePath || filePath.trim() === '') {
			return;
		}

		console.log('Fetching file:', filePath);
		const abortController = new AbortController();

		// Fetch GeoJSON from server
		fetchVectorFileByPath(filePath, abortController.signal)
			.then((result) => {
				console.log('result', result);
				// Check if still valid
				if (abortController.signal.aborted) return;
				// Check if file path changed or component unmounted
				if (selectedFile !== filePath) return;
				// Check if value type is still 'file' (might not be set yet, that's ok)
				if (value && value.type !== 'file') return;

				if (result.error) {
					parseError = result.error;
				} else if (result.data) {
					const crs = extractCRS(result.data);

					// Check if the geometry/crs actually changed before calling onchange
					const geometryChanged =
						!value?.geometry || JSON.stringify(value.geometry) !== JSON.stringify(result.data);
					const crsChanged = crs !== value?.crs;
					const fileChanged = value?.file !== filePath;

					console.log('geometryChanged', geometryChanged);
					console.log('crsChanged', crsChanged);
					console.log('fileChanged', fileChanged);

					// Only call onchange if something actually changed
					if (geometryChanged || crsChanged || fileChanged) {
						const updatedValue: RegionData = {
							...(value || {}),
							type: 'file',
							geometry: result.data,
							crs: crs,
							file: filePath
						};
						console.log('Calling onchange with geometry:', updatedValue);
						onchange?.(updatedValue);
					}
					parseError = null;
				}
			})
			.catch((err) => {
				if (abortController.signal.aborted) return;
				if (selectedFile !== filePath) return;

				if (err instanceof Error && err.name !== 'AbortError') {
					parseError = `Failed to load file from server: ${err.message}`;
				}
			});

		// Cleanup: abort request when effect re-runs or component unmounts
		return () => {
			abortController.abort();
		};
	});
</script>

<div class="polygon-file-mode">
	<FileUploader
		projectName={currentProject || undefined}
		kind="region"
		autoUpload={true}
		accept={['.geojson', '.json', '.gpkg', '.shp', '.zip']}
		labelDescription="Upload a GeoJSON, GeoPackage, or Shapefile (as .zip). Max file size is 10MB."
		onfilechange={handleFileChange}
		onerror={handleFileError}
	/>

	{#if selectedFile}
		<div>
			<p><strong>Selected file:</strong> {selectedFile}</p>
		</div>
	{/if}

	{#if parseError}
		<div role="alert">
			{parseError}
		</div>
	{/if}
</div>
