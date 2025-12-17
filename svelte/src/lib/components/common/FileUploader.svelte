<script lang="ts">
	import { uploadProjectFile } from '$lib/services/projects';
	import { FileUploaderDropContainer } from 'carbon-components-svelte';

	// Props
	let {
		accept = ['.geojson', '.json', '.gpkg', '.shp'],
		maxSize = 10 * 1024 * 1024, // 10MB default
		labelDescription = 'Max file size is 10MB. Supported formats: GeoJSON, JSON, GeoPackage, Shapefile',
		projectName,
		kind,
		path,
		autoUpload = false,
		onfilechange,
		onerror
	}: {
		accept?: string[];
		maxSize?: number;
		labelDescription?: string;
		projectName?: string;
		kind?: string;
		path?: string;
		autoUpload?: boolean;
		onfilechange?: (file: File | null, uploadedPath?: string) => void;
		onerror?: (error: string) => void;
	} = $props();

	let currentFile = $state<File | null>(null);
	let errorMessage = $state<string | null>(null);
	let uploading = $state(false);

	function normalizePath(basePath: string, fileName: string): string {
		const normalized = basePath.endsWith('/') ? basePath.slice(0, -1) : basePath;
		return `${normalized}/${fileName}`;
	}

	async function handleFileChange(event: CustomEvent<readonly File[]>) {
		const newFiles = event.detail;
		errorMessage = null;

		if (!newFiles || newFiles.length === 0) {
			currentFile = null;
			onfilechange?.(null);
			return;
		}

		const file = newFiles[0];

		// Validate file size
		if (file.size > maxSize) {
			const sizeMB = (maxSize / (1024 * 1024)).toFixed(0);
			errorMessage = `File size exceeds ${sizeMB}MB limit`;
			onerror?.(errorMessage);
			return;
		}

		// Validate file type
		const fileName = file.name.toLowerCase();
		const isValidType = accept.some((ext) => fileName.endsWith(ext));
		if (!isValidType) {
			errorMessage = `Invalid file type. Accepted: ${accept.join(', ')}`;
			onerror?.(errorMessage);
			return;
		}

		currentFile = file;

		// Auto-upload if enabled
		if (autoUpload && projectName && kind) {
			await uploadFile(file);
		} else {
			// Manual mode: just pass file with constructed path
			const constructedPath = path ? normalizePath(path, file.name) : undefined;
			onfilechange?.(file, constructedPath);
		}
	}

	async function uploadFile(file: File) {
		uploading = true;
		errorMessage = null;

		try {
			const filename = path ? normalizePath(path, file.name) : undefined;
			const result = await uploadProjectFile(projectName!, kind!, file, filename);

			if (result.error) {
				errorMessage = result.error;
				onerror?.(result.error);
				onfilechange?.(null);
			} else {
				const uploadedPath = (result.data as any)?.path;
				onfilechange?.(file, uploadedPath);
			}
		} catch (error) {
			const errorMsg = error instanceof Error ? error.message : 'Failed to upload file';
			errorMessage = errorMsg;
			onerror?.(errorMsg);
			onfilechange?.(null);
		} finally {
			uploading = false;
		}
	}
</script>

<div class="file-uploader-wrapper">
	<FileUploaderDropContainer
		labelText={labelDescription}
		{accept}
		on:change={handleFileChange}
		disabled={uploading}
	/>

	{#if uploading}
		<div class="upload-status" role="status">Uploading...</div>
	{/if}

	{#if errorMessage}
		<div class="error-message" role="alert">
			{errorMessage}
		</div>
	{/if}
</div>
