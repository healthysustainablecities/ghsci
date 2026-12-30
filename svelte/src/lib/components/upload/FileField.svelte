<script lang="ts" module>
	/** A file as the settings keep it, for display. */
	export type StoredFile = { filename: string; sizeBytes?: number | null };
	export type UploadedFile = { path: string; filename: string; sizeBytes: number };
</script>

<script lang="ts">
	import { tick, type Snippet } from 'svelte';
	import { uploadProfilesQuery } from '#lib/api/queries.js';
	import { uploadFile, type UploadKind, type UploadResult } from '#lib/api/uploads.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import type { FieldControl } from '#lib/components/ui/field/index.js';
	import { Progress } from '#lib/components/ui/progress/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { formatBytes } from '#lib/utils.js';
	import { FileDropzone } from '#lib/components/ui/file-dropzone/index.js';

	// A file sent to the server when it is chosen. It shows the one the settings have
	// (`stored`), which stays until another has arrived. What each kind of file may be is
	// the server's to say.
	let {
		kind,
		stored,
		onfile,
		onremove,
		check,
		busy = $bindable(false),
		...control
	}: Partial<FieldControl> & {
		kind: UploadKind;
		stored: StoredFile | null;
		onfile: (file: UploadedFile) => void;
		onremove?: () => void;
		/** Why a file that arrived cannot be used here; null when it can. */
		check?: (result: UploadResult) => string | null;
		/** While a file is being sent, which ends with this field. */
		busy?: boolean;
	} = $props();

	const profiles = uploadProfilesQuery();
	const profile = $derived(profiles.data?.[kind]);

	let sending = $state.raw<{ filename: string; share: number; stop: AbortController } | null>(null);
	let failure = $state<string | null>(null);
	const error = $derived(
		failure && stored
			? m.upload_still_using({ problem: failure, filename: stored.filename })
			: failure
	);

	const uid = $props.id();
	/** The button that was pressed is gone: focus goes on to the one in its place. */
	async function passFocus(id: string | undefined): Promise<void> {
		await tick();
		if (id && document.activeElement === document.body)
			document.getElementById(id)?.focus({ preventScroll: true });
	}

	async function send(file: File): Promise<void> {
		const stop = new AbortController();
		const mine = () => sending?.stop === stop;
		sending = { filename: file.name, share: 0, stop };
		failure = null;
		busy = true;
		void passFocus(`${uid}-cancel`);
		try {
			const result = await uploadFile(file, kind, {
				signal: stop.signal,
				onprogress: (share) => {
					if (mine()) sending = { filename: file.name, share, stop };
				}
			});
			if (!mine()) return;
			failure = check?.(result) ?? null;
			if (!failure)
				onfile({ path: result.path, filename: result.filename, sizeBytes: result.size_bytes });
		} catch (problem) {
			if (!stop.signal.aborted)
				failure = problem instanceof Error ? problem.message : m.upload_failed();
		} finally {
			if (mine()) {
				sending = null;
				busy = false;
				void passFocus(control.id);
			}
		}
	}

	// Leaving stops it: nobody is left to take the file.
	$effect(() => () => sending?.stop.abort());
</script>

{#snippet row(filename: string, detail: string | null, actions: Snippet)}
	<div
		class="border-input bg-muted/40 flex min-h-11 flex-wrap items-center gap-x-3 gap-y-1 rounded-lg border px-3 py-1.5 text-sm"
	>
		<span class="min-w-0 flex-1 truncate font-medium" title={filename}>{filename}</span>
		{#if detail}<span class="text-muted-foreground text-xs">{detail}</span>{/if}
		<span class="flex gap-1">{@render actions()}</span>
	</div>
{/snippet}

{#snippet progress()}
	{const { filename, share, stop } = $derived(sending!)}
	{#snippet cancel()}
		<Button id="{uid}-cancel" variant="ghost" size="sm" onclick={() => stop.abort()}>
			{m.upload_cancel()}
		</Button>
	{/snippet}
	<div class="space-y-1.5">
		{@render row(filename, null, cancel)}
		<Progress value={Math.round(share * 100)} aria-label={m.upload_uploading({ filename })} />
	</div>
{/snippet}

{#snippet present(choose: () => void)}
	{#snippet actions()}
		<Button
			variant="ghost"
			size="sm"
			id={control.id}
			aria-label={m.upload_replace_label({ filename: stored!.filename })}
			aria-describedby={control['aria-describedby']}
			onclick={choose}
		>
			{m.upload_replace()}
		</Button>
		{#if onremove}
			<Button
				variant="ghost"
				size="sm"
				aria-label={m.upload_remove_label({ filename: stored!.filename })}
				onclick={() => {
					onremove();
					void passFocus(control.id);
				}}
			>
				{m.upload_remove()}
			</Button>
		{/if}
	{/snippet}
	{@render row(
		stored!.filename,
		stored!.sizeBytes ? formatBytes(stored!.sizeBytes) : null,
		actions
	)}
{/snippet}

<!-- While sending too: a file dropped then would otherwise open in the browser. -->
<FileDropzone
	{...control}
	accept={profile?.accept}
	maxSizeBytes={profile?.max_size_bytes}
	disabled={!!sending}
	{error}
	onselect={send}
	children={sending ? progress : stored ? present : undefined}
/>
