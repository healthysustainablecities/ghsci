<script lang="ts">
	import { uploadFile, type UploadKind } from '$lib/api/uploads';
	import { uploadProfilesQuery } from '$lib/api/queries';
	import FileDropzone, { formatBytes } from './FileDropzone.svelte';

	// The reusable "pick/drop a file → get a server path" unit. Composes the
	// presentational FileDropzone with the upload call and owns the
	// idle → uploading → uploaded → error state. Its type/size constraints are
	// read from the backend `kind` profile (single source of truth — the client
	// can't drift from what the server enforces). Emits the stored path.
	let {
		kind,
		onuploaded,
		disabled = false
	}: {
		kind: UploadKind;
		onuploaded: (path: string) => void;
		disabled?: boolean;
	} = $props();

	const profiles = uploadProfilesQuery();
	const profile = $derived(profiles.data?.[kind]);
	const accept = $derived(profile?.accept ?? '');
	const maxSizeBytes = $derived(profile?.max_size_bytes);

	let status = $state<'idle' | 'uploading' | 'uploaded' | 'error'>('idle');
	let filename = $state<string | null>(null);
	let sizeBytes = $state<number | null>(null);
	let error = $state<string | null>(null);

	async function handleSelect(file: File): Promise<void> {
		status = 'uploading';
		filename = file.name;
		error = null;
		try {
			const result = await uploadFile(file, kind);
			filename = result.filename;
			sizeBytes = result.size_bytes;
			status = 'uploaded';
			onuploaded(result.path);
		} catch (e) {
			status = 'error';
			error = e instanceof Error ? e.message : 'Upload failed';
		}
	}

	function reset(): void {
		status = 'idle';
		filename = null;
		sizeBytes = null;
		error = null;
	}
</script>

{#if status === 'uploaded'}
	<div
		class="border-input bg-muted/40 flex items-center justify-between gap-3 rounded-lg border px-4 py-3 text-sm"
	>
		<div class="min-w-0">
			<p class="truncate font-medium">{filename}</p>
			{#if sizeBytes != null}
				<p class="text-muted-foreground text-xs">{formatBytes(sizeBytes)} · uploaded</p>
			{/if}
		</div>
		<button
			type="button"
			class="text-muted-foreground hover:text-foreground text-xs"
			onclick={reset}
		>
			Replace
		</button>
	</div>
{:else}
	<FileDropzone
		{accept}
		{maxSizeBytes}
		disabled={disabled || status === 'uploading'}
		onselect={handleSelect}
		onreject={(reason) => (error = reason)}
	/>

	{#if status === 'uploading'}
		<p class="text-muted-foreground mt-2 flex items-center gap-2 text-sm" aria-live="polite">
			<span
				class="h-3.5 w-3.5 animate-spin rounded-full border-2 border-current border-t-transparent"
			></span>
			Uploading {filename}…
		</p>
	{/if}
	{#if error}
		<p class="text-destructive mt-2 text-sm" role="alert">{error}</p>
	{/if}
{/if}
