<script lang="ts">
	import { untrack } from 'svelte';
	import { formatBytes } from '#lib/utils.js';
	import { uploadFile, type UploadKind } from '#lib/api/uploads.js';
	import { uploadProfilesQuery } from '#lib/api/queries.js';
	import FileDropzone from './FileDropzone.svelte';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import * as m from '#lib/paraglide/messages.js';

	// The reusable "pick/drop a file → get a server path" unit. Composes the
	// presentational FileDropzone with the upload call and owns the
	// idle → uploading → uploaded → error state. Its type/size constraints are
	// read from the backend `kind` profile (single source of truth — the client
	// can't drift from what the server enforces). Emits the stored path plus the
	// human filename + size so callers can persist them for re-display.
	//
	// `initialFilename`/`initialSize` let a caller restore the "uploaded" summary
	// for a file chosen in a previous session (the component is stateless across
	// remounts) — so switching tabs and coming back still shows the file.
	let {
		kind,
		onuploaded,
		initialFilename = null,
		initialSize = null,
		disabled = false
	}: {
		kind: UploadKind;
		onuploaded: (result: { path: string; filename: string; sizeBytes: number }) => void;
		initialFilename?: string | null;
		initialSize?: number | null;
		disabled?: boolean;
	} = $props();

	const profiles = uploadProfilesQuery();
	const profile = $derived(profiles.data?.[kind]);
	const accept = $derived(profile?.accept ?? '');
	const maxSizeBytes = $derived(profile?.max_size_bytes);

	// Seed once from the caller's restored values: a known filename → show the
	// summary. `untrack` marks this as a deliberate initial read of the props
	// (not a reactive dependency) — the fields are owned locally afterwards.
	let status = $state<'idle' | 'uploading' | 'uploaded' | 'error'>(
		untrack(() => initialFilename) ? 'uploaded' : 'idle'
	);
	let filename = $state<string | null>(untrack(() => initialFilename));
	let sizeBytes = $state<number | null>(untrack(() => initialSize));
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
			onuploaded({ path: result.path, filename: result.filename, sizeBytes: result.size_bytes });
		} catch (e) {
			status = 'error';
			error = e instanceof Error ? e.message : m.upload_failed();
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
				<p class="text-muted-foreground text-xs">
					{m.upload_done({ size: formatBytes(sizeBytes) })}
				</p>
			{/if}
		</div>
		<button
			type="button"
			class="text-muted-foreground hover:text-foreground text-xs"
			onclick={reset}
		>
			{m.upload_replace()}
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
			<Spinner class="size-3.5" aria-hidden="true" />
			{m.upload_uploading({ filename: filename ?? '' })}
		</p>
	{/if}
	{#if error}
		<p class="text-destructive mt-2 text-sm" role="alert">{error}</p>
	{/if}
{/if}
