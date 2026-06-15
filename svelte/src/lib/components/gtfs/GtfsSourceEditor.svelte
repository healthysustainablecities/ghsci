<script lang="ts">
	// Public-transport (GTFS) source editor. GTFS is OPTIONAL — a project may have
	// zero feeds. A feed entry is only ever written to the draft when it is
	// COMPLETE (a source_path + non-empty provenance), so an in-progress feed never
	// invalidates ProjectConfig and blocks the Explore map. Uploading a .zip appends
	// a feed seeded with valid editable defaults; the provenance inputs refine them.
	// "Fetch from a service" is the reserved seam for the region-based selector.
	import { Trash2 } from '@lucide/svelte';
	import { Label } from '$lib/components/ui/label';
	import { Input } from '$lib/components/ui/input';
	import { Select } from '$lib/components/ui/select';
	import { Button } from '$lib/components/ui/button';
	import { FileDropzone } from '$lib/components/ui/file-dropzone';
	import { uploadFile } from '$lib/api/uploads';
	import { uploadProfilesQuery } from '$lib/api/queries';
	import { projectStore, type GtfsSource, type GtfsMetadata } from '$lib/stores/project.svelte';

	const LOADER = 'gtfs_loader';
	type Mode = 'upload' | 'fetch';
	let mode = $state<Mode>('upload');

	const feeds = $derived(projectStore.config.sources.gtfs ?? []);

	// The shared service date is per-entry in the backend but logically
	// project-wide: read it from the first feed, write it to every feed (YYYYMMDD).
	const repDate = $derived(feeds[0]?.params.representative_date ?? '');
	const dateInput = $derived(
		repDate ? `${repDate.slice(0, 4)}-${repDate.slice(4, 6)}-${repDate.slice(6, 8)}` : ''
	);

	// Dropzone accept/size come from the server profile (same source the backend
	// enforces), so client and server can't drift.
	const profiles = uploadProfilesQuery();
	const gtfsProfile = $derived(
		(profiles.data as Record<string, { accept: string; max_size_bytes: number }> | undefined)?.[
			'gtfs_zip'
		]
	);

	let uploading = $state(false);
	let uploadError = $state<string | null>(null);

	function writeFeeds(next: GtfsSource[]): void {
		projectStore.config.sources.gtfs = next;
	}
	function removeFeed(i: number): void {
		writeFeeds(feeds.filter((_, idx) => idx !== i));
	}

	function setRepDate(iso: string): void {
		const yyyymmdd = iso.replace(/-/g, '') || undefined;
		writeFeeds(
			feeds.map((f) => ({ ...f, params: { ...f.params, representative_date: yyyymmdd } }))
		);
	}
	function setMeta(i: number, meta: Partial<GtfsMetadata>): void {
		writeFeeds(
			feeds.map((f, idx) => (idx === i ? { ...f, metadata: { ...f.metadata, ...meta } } : f))
		);
	}

	// Upload → append a COMPLETE feed entry (valid default provenance, so the draft
	// stays valid). The provenance inputs let the user correct the defaults.
	async function onAddFile(file: File): Promise<void> {
		uploading = true;
		uploadError = null;
		try {
			const r = await uploadFile(file, 'gtfs_zip');
			const title = r.filename.replace(/\.zip$/i, '');
			writeFeeds([
				...feeds,
				{
					loader: LOADER,
					preset: null,
					params: { source_path: r.path, representative_date: repDate || undefined },
					metadata: {
						title,
						attribution: title,
						license: 'Unknown',
						citations: [r.filename],
						short_name: r.filename
					}
				}
			]);
		} catch (e) {
			uploadError = e instanceof Error ? e.message : 'Upload failed';
		} finally {
			uploading = false;
		}
	}
</script>

<div class="space-y-6">
	<div class="space-y-2">
		<Label for="gtfs-mode">Source</Label>
		<Select id="gtfs-mode" value={mode} onchange={(e) => (mode = e.currentTarget.value as Mode)}>
			<option value="upload">Upload GTFS .zip feed(s)</option>
			<option value="fetch">Fetch from a service (coming soon)</option>
		</Select>
	</div>

	{#if mode === 'fetch'}
		<p class="text-muted-foreground rounded-lg border border-dashed px-4 py-6 text-sm">
			Discovering feeds for your region from an aggregator (Mobility Database / Transitland) is
			coming soon. For now, switch to <strong>Upload</strong> and drop your GTFS .zip below.
		</p>
	{:else}
		<div class="space-y-1.5">
			<Label>Add a GTFS feed</Label>
			<FileDropzone
				accept={gtfsProfile?.accept ?? '.zip'}
				maxSizeBytes={gtfsProfile?.max_size_bytes}
				disabled={uploading}
				hint="Drop a GTFS .zip feed (or click to choose)"
				onselect={onAddFile}
				onreject={(reason) => (uploadError = reason)}
			/>
			{#if uploading}
				<p class="text-muted-foreground mt-1 flex items-center gap-2 text-sm">
					<span
						class="h-3.5 w-3.5 animate-spin rounded-full border-2 border-current border-t-transparent"
					></span>
					Uploading…
				</p>
			{/if}
			{#if uploadError}
				<p class="text-destructive mt-1 text-sm" role="alert">{uploadError}</p>
			{/if}
		</div>

		{#if feeds.length > 0}
			<div class="space-y-2">
				<Label for="gtfs-date">Representative service date</Label>
				<Input
					id="gtfs-date"
					type="date"
					value={dateInput}
					oninput={(e) => setRepDate(e.currentTarget.value)}
				/>
				<p class="text-muted-foreground text-xs">
					A typical service day (e.g. a midweek Wednesday) the feeds run — headways are computed for
					this date, and it applies to every feed. Apply fails if a feed has no service then.
				</p>
			</div>
		{/if}

		<div class="space-y-4">
			{#each feeds as feed, i (i)}
				<div class="bg-card text-card-foreground space-y-4 rounded-xl border p-4 shadow-sm">
					<div class="flex items-center justify-between gap-3">
						<div class="min-w-0">
							<p class="truncate text-sm font-semibold">{feed.metadata.title || `Feed ${i + 1}`}</p>
							{#if feed.metadata.short_name}
								<p class="text-muted-foreground truncate font-mono text-xs">
									{feed.metadata.short_name}
								</p>
							{/if}
						</div>
						<Button
							variant="ghost"
							size="icon-sm"
							onclick={() => removeFeed(i)}
							aria-label="Remove feed"
						>
							<Trash2 class="size-4" />
						</Button>
					</div>

					<div class="grid gap-3 sm:grid-cols-2">
						<div class="space-y-1.5">
							<Label for={`gtfs-title-${i}`}>Feed name</Label>
							<Input
								id={`gtfs-title-${i}`}
								value={feed.metadata.title}
								oninput={(e) => setMeta(i, { title: e.currentTarget.value })}
								placeholder="e.g. Transport for London"
							/>
						</div>
						<div class="space-y-1.5">
							<Label for={`gtfs-attr-${i}`}>Operator / attribution</Label>
							<Input
								id={`gtfs-attr-${i}`}
								value={feed.metadata.attribution}
								oninput={(e) => setMeta(i, { attribution: e.currentTarget.value })}
								placeholder="© Transport for London"
							/>
						</div>
						<div class="space-y-1.5">
							<Label for={`gtfs-lic-${i}`}>License</Label>
							<Input
								id={`gtfs-lic-${i}`}
								value={feed.metadata.license}
								oninput={(e) => setMeta(i, { license: e.currentTarget.value })}
								placeholder="e.g. CC-BY-4.0"
							/>
						</div>
						<div class="space-y-1.5">
							<Label for={`gtfs-cite-${i}`}>Source / citation</Label>
							<Input
								id={`gtfs-cite-${i}`}
								value={feed.metadata.citations[0] ?? ''}
								oninput={(e) =>
									setMeta(i, { citations: e.currentTarget.value ? [e.currentTarget.value] : [] })}
								placeholder="Open-data portal or feed URL"
							/>
						</div>
					</div>
				</div>
			{/each}

			{#if feeds.length === 0}
				<p class="text-muted-foreground text-sm">
					Public transport is optional. Drop a GTFS feed above to add transit stops and enable the
					transit-access indicators.
				</p>
			{/if}
		</div>
	{/if}
</div>
