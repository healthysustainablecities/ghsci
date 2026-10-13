<script lang="ts">
	import { Label } from '#lib/components/ui/label/index.js';
	import { FileDropzone } from '#lib/components/ui/file-dropzone/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import * as m from '#lib/paraglide/messages.js';

	let {
		accept = '.zip',
		maxSizeBytes,
		hasServiceDate,
		uploading = false,
		error = null,
		onselect,
		onreject
	}: {
		accept?: string;
		maxSizeBytes?: number;
		hasServiceDate: boolean;
		uploading?: boolean;
		error?: string | null;
		onselect: (file: File) => void | Promise<void>;
		onreject: (reason: string) => void;
	} = $props();
</script>

<div class="space-y-1.5">
	<Label>{m.gtfs_add_feed()}</Label>
	<FileDropzone
		{accept}
		{maxSizeBytes}
		disabled={uploading}
		hint={hasServiceDate ? m.gtfs_drop_hint() : m.gtfs_drop_hint_no_date()}
		{onselect}
		onreject={(reason) => onreject(reason)}
	/>
	{#if uploading}
		<p class="text-muted-foreground mt-1 flex items-center gap-2 text-sm">
			<Spinner class="size-3.5" aria-hidden="true" />
			{m.gtfs_uploading()}
		</p>
	{/if}
	{#if error}
		<p class="text-destructive mt-1 text-sm" role="alert">{error}</p>
	{/if}
</div>
