<script lang="ts">
	// Public-transport (GTFS) source editor. GTFS is OPTIONAL — a project may have
	// zero feeds. A feed entry is only ever written to the draft when it is
	// COMPLETE (a source_path or a fetch spec + non-empty provenance), so an
	// in-progress feed never invalidates ProjectConfig and blocks the Explore map.
	//   • Upload mode: drop a .zip → appends a feed seeded with valid defaults.
	//   • Fetch mode: pick a provider → feeds covering the project's region are
	//     listed; "Add" appends a feed that's downloaded at apply.
	import { Plus, Trash2 } from '@lucide/svelte';
	import { Label } from '$lib/components/ui/label';
	import { Input } from '$lib/components/ui/input';
	import { Select } from '$lib/components/ui/select';
	import { Button } from '$lib/components/ui/button';
	import { DatePicker } from '$lib/components/ui/date-picker';
	import { FileDropzone } from '$lib/components/ui/file-dropzone';
	import { uploadFile } from '$lib/api/uploads';
	import { uploadProfilesQuery } from '$lib/api/queries';
	import { problemMessage } from '$lib/api/submit';
	import { regionPreviewQuery, type RegionInput } from '$lib/api/queries';
	import { gtfsFeedsQuery, type GtfsProvider, type GtfsFeedCandidate } from '$lib/api/gtfs';
	import { projectStore, type GtfsSource, type GtfsMetadata } from '$lib/stores/project.svelte';

	const LOADER = 'gtfs_loader';
	type Mode = 'upload' | 'fetch';
	let mode = $state<Mode>('upload');
	let provider = $state<GtfsProvider>('mobilitydatabase');

	const feeds = $derived(projectStore.config.sources.gtfs ?? []);

	function todayYyyymmdd(): string {
		const d = new Date();
		const y = d.getFullYear();
		const m = String(d.getMonth() + 1).padStart(2, '0');
		const day = String(d.getDate()).padStart(2, '0');
		return `${y}${m}${day}`;
	}

	// The shared service date is per-entry in the backend but logically
	// project-wide: read it from the first feed, write it to every feed (YYYYMMDD).
	let serviceDate = $state(todayYyyymmdd());
	$effect(() => {
		const configured = feeds[0]?.params.representative_date;
		if (configured && configured !== serviceDate) serviceDate = configured;
		if (feeds.length > 0 && !configured && serviceDate) {
			writeFeeds(
				feeds.map((f) => ({ ...f, params: { ...f.params, representative_date: serviceDate } }))
			);
		}
	});
	const hasServiceDate = $derived(/^\d{8}$/.test(serviceDate));

	function writeFeeds(next: GtfsSource[]): void {
		projectStore.config.sources.gtfs = next;
	}
	function removeFeed(i: number): void {
		writeFeeds(feeds.filter((_, idx) => idx !== i));
	}
	function setRepDate(iso: string): void {
		serviceDate = iso;
		writeFeeds(
			feeds.map((f) => ({ ...f, params: { ...f.params, representative_date: iso || undefined } }))
		);
	}
	function setMeta(i: number, meta: Partial<GtfsMetadata>): void {
		writeFeeds(
			feeds.map((f, idx) => (idx === i ? { ...f, metadata: { ...f.metadata, ...meta } } : f))
		);
	}

	// --- Upload mode ------------------------------------------------------
	const profiles = uploadProfilesQuery();
	const gtfsProfile = $derived(
		(profiles.data as Record<string, { accept: string; max_size_bytes: number }> | undefined)?.[
			'gtfs_zip'
		]
	);
	let uploading = $state(false);
	let uploadError = $state<string | null>(null);
	let addError = $state<string | null>(null);

	function requireServiceDate(): boolean {
		if (hasServiceDate) {
			addError = null;
			return true;
		}
		addError = 'Choose a representative service date before adding a GTFS feed.';
		return false;
	}

	async function onAddFile(file: File): Promise<void> {
		if (!requireServiceDate()) return;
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
					params: { source_path: r.path, representative_date: serviceDate },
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

	// --- Fetch mode (region-based discovery) ------------------------------
	// Feeds are discovered by the DRAFT region's bbox — so the selector works as
	// soon as a Region is configured, BEFORE the project is applied (the applied
	// /region feature only exists post-ingest). A `bounds` region carries its bbox
	// directly; other kinds (place/file/wkt/geojson) resolve via region-preview.
	function previewable(r: RegionInput | null | undefined): boolean {
		if (!r) return false;
		if (r.kind === 'bounds') return Array.isArray(r.bbox) && r.bbox.length === 4;
		if (r.kind === 'place') return !!r.query;
		if (r.kind === 'wkt') return !!r.wkt;
		if (r.kind === 'geojson') return !!r.geojson;
		if (r.kind === 'file') return !!r.path;
		return false;
	}
	const region = $derived(projectStore.config.region as RegionInput | null | undefined);
	const directBbox = $derived(
		region?.kind === 'bounds' && Array.isArray(region.bbox) && region.bbox.length === 4
			? (region.bbox as [number, number, number, number])
			: undefined
	);
	const regionPreview = regionPreviewQuery(() =>
		mode === 'fetch' && !directBbox && previewable(region) ? (region as RegionInput) : null
	);
	const bbox = $derived(
		directBbox ??
			(regionPreview.data as { bbox?: [number, number, number, number] } | undefined)?.bbox
	);
	const feedsQuery = gtfsFeedsQuery(
		() => (mode === 'fetch' ? bbox : undefined),
		() => provider
	);
	const candidates = $derived(feedsQuery.data?.feeds ?? []);
	const addedFeedIds = $derived(new Set(feeds.map((f) => f.params.fetch?.feed_id).filter(Boolean)));

	function onAddCandidate(c: GtfsFeedCandidate): void {
		if (!requireServiceDate()) return;
		writeFeeds([
			...feeds,
			{
				loader: LOADER,
				preset: null,
				params: {
					fetch: {
						provider: c.provider,
						feed_id: c.id,
						...(c.download_url ? { download_url: c.download_url } : {})
					},
					representative_date: serviceDate
				},
				metadata: {
					title: c.name,
					attribution: c.operator || c.name,
					license: c.license || 'Unknown',
					citations: [c.location || c.provider]
				}
			}
		]);
	}
</script>

<div class="space-y-6">
	<div class="space-y-2">
		<Label for="gtfs-date">Representative service date</Label>
		<DatePicker
			id="gtfs-date"
			bind:value={serviceDate}
			aria-invalid={!!addError && !hasServiceDate}
			onValueChange={setRepDate}
		/>
		<p class="text-muted-foreground text-xs">
			A typical service day (e.g. a midweek Wednesday) the feeds run — headways are computed for
			this date, and it applies to every feed. Apply fails if a feed has no service then.
		</p>
		{#if addError}
			<p class="text-destructive text-sm" role="alert">{addError}</p>
		{/if}
	</div>

	<div class="space-y-2">
		<Label for="gtfs-mode">Source</Label>
		<Select id="gtfs-mode" value={mode} onchange={(e) => (mode = e.currentTarget.value as Mode)}>
			<option value="upload">Upload GTFS .zip feed(s)</option>
			<option value="fetch">Find feeds for my region</option>
		</Select>
	</div>

	{#if mode === 'upload'}
		<div class="space-y-1.5">
			<Label>Add a GTFS feed</Label>
			<FileDropzone
				accept={gtfsProfile?.accept ?? '.zip'}
				maxSizeBytes={gtfsProfile?.max_size_bytes}
				disabled={uploading}
				hint={hasServiceDate
					? 'Drop a GTFS .zip feed (or click to choose)'
					: 'Choose a representative date first, then add a GTFS .zip feed'}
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
	{:else}
		<div class="space-y-2">
			<Label for="gtfs-provider">Feed source</Label>
			<Select
				id="gtfs-provider"
				value={provider}
				onchange={(e) => (provider = e.currentTarget.value as GtfsProvider)}
			>
				<option value="mobilitydatabase">Mobility Database (no key needed)</option>
				<option value="transitland">Transitland (needs an API key)</option>
			</Select>
		</div>

		<div class="space-y-2">
			{#if !previewable(region)}
				<p class="text-muted-foreground text-sm">
					Set your project <a href="/settings/region" class="underline">Region</a> first — feeds are discovered
					by the region's bounding box.
				</p>
			{:else if !bbox && regionPreview.isPending}
				<p class="text-muted-foreground flex items-center gap-2 text-sm">
					<span
						class="h-3.5 w-3.5 animate-spin rounded-full border-2 border-current border-t-transparent"
					></span>
					Resolving your region…
				</p>
			{:else if !bbox}
				<p class="text-muted-foreground text-sm">
					Couldn't resolve your <a href="/settings/region" class="underline">Region</a>'s bounding
					box — reopen Region settings and confirm it previews.
				</p>
			{:else if feedsQuery.isPending}
				<p class="text-muted-foreground flex items-center gap-2 text-sm">
					<span
						class="h-3.5 w-3.5 animate-spin rounded-full border-2 border-current border-t-transparent"
					></span>
					Searching feeds for your region…
				</p>
			{:else if feedsQuery.isError}
				<p class="text-destructive text-sm" role="alert">
					{problemMessage(feedsQuery.error, 'Feed discovery failed.')}
				</p>
			{:else if candidates.length === 0}
				<p class="text-muted-foreground text-sm">
					No feeds found for this region from this provider.
				</p>
			{:else}
				<ul class="divide-y rounded-xl border">
					{#each candidates as c (c.id)}
						<li class="flex items-center gap-3 px-4 py-2.5">
							<div class="min-w-0 flex-1">
								<p class="truncate text-sm font-medium">{c.name}</p>
								<p class="text-muted-foreground truncate text-xs">
									{[c.operator, c.location, c.license].filter(Boolean).join(' · ')}
								</p>
							</div>
							<Button
								variant="outline"
								size="sm"
								class="gap-1"
								disabled={addedFeedIds.has(c.id) || !hasServiceDate}
								title={!hasServiceDate
									? 'Choose a representative service date before adding a feed'
									: undefined}
								onclick={() => onAddCandidate(c)}
							>
								<Plus class="size-4" />
								{addedFeedIds.has(c.id) ? 'Added' : 'Add'}
							</Button>
						</li>
					{/each}
				</ul>
			{/if}
		</div>
	{/if}

	<div class="space-y-4">
		{#each feeds as feed, i (i)}
			<div class="bg-card text-card-foreground space-y-4 rounded-xl border p-4 shadow-sm">
				<div class="flex items-center justify-between gap-3">
					<div class="min-w-0">
						<p class="truncate text-sm font-semibold">{feed.metadata.title || `Feed ${i + 1}`}</p>
						{#if feed.params.fetch}
							<p class="text-muted-foreground truncate text-xs">via {feed.params.fetch.provider}</p>
						{:else if feed.metadata.short_name}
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
				Public transport is optional. Add a GTFS feed (upload a .zip or find one for your region) to
				add transit stops and enable the transit-access indicators.
			</p>
		{/if}
	</div>
</div>
