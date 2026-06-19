<script lang="ts">
	import { Label } from '$lib/components/ui/label';
	import { FileDropzone } from '$lib/components/ui/file-dropzone';

	let {
		accept = '.zip',
		maxSizeBytes,
		disabled = false,
		hasServiceDate,
		uploading = false,
		error = null,
		onselect,
		onreject
	}: {
		accept?: string;
		maxSizeBytes?: number;
		disabled?: boolean;
		hasServiceDate: boolean;
		uploading?: boolean;
		error?: string | null;
		onselect: (file: File) => void | Promise<void>;
		onreject: (reason: string) => void;
	} = $props();
</script>

<div class="space-y-1.5">
	<Label>Add a GTFS feed</Label>
	<FileDropzone
		{accept}
		{maxSizeBytes}
		disabled={disabled || uploading}
		hint={hasServiceDate
			? 'Drop a GTFS .zip feed (or click to choose)'
			: 'Choose a representative date first, then add a GTFS .zip feed'}
		{onselect}
		onreject={(reason) => onreject(reason)}
	/>
	{#if uploading}
		<p class="text-muted-foreground mt-1 flex items-center gap-2 text-sm">
			<span
				class="h-3.5 w-3.5 animate-spin rounded-full border-2 border-current border-t-transparent"
			></span>
			Uploading and checking feed...
		</p>
	{/if}
	{#if error}
		<p class="text-destructive mt-1 text-sm" role="alert">{error}</p>
	{/if}
</div>
