<script lang="ts">
	// Data: the project's raw-source inventory — every external file the
	// pipeline read or fetched at ingest time (population rasters, OSM
	// extracts, region files, GTFS feeds), with provenance (provider, license,
	// citations, coverage, CRS, footprint, sha256, ingest run). Metadata only;
	// exploring INGESTED data is the analysis map's job.
	//
	// Grouped by SOURCE rather than by file, because "what data is this project
	// built on, and is it still good" is the question — the files under a source
	// are an implementation detail of one answer. One card open at a time: that
	// invariant is also what keeps a single map mounted, since every map holds a
	// WebGL context and a browser allows a page only a handful.
	import { Check, Copy, ExternalLink } from '@lucide/svelte';
	import * as m from '#lib/paraglide/messages.js';
	import { problemMessage } from '#lib/api/submit.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import { lastFailure } from '#lib/api/lastFailure.svelte.js';
	import { projectAssetsQuery, type AssetItem, type AssetRead } from '#lib/api/assets.js';
	import { projectPath } from '#lib/nav/paths.js';
	import {
		cn,
		formatBytes,
		formatCalendarDate,
		formatDateTime,
		formatVintage,
		rankIn
	} from '#lib/utils.js';
	import { isValidBbox } from '#lib/components/map/mapCamera.js';
	import { conditionDotClass, conditionTextClass } from '#lib/components/ui/status-pill/index.js';
	import { layerName, type Condition } from '#lib/workflow/vocabulary.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import CitySnapshots from '#lib/components/project/CitySnapshots.svelte';
	import FamilyCard from '#lib/components/indicators/FamilyCard.svelte';
	import MapPreview from '#lib/components/widgets/MapPreview.svelte';
	import type * as GeoJSON from 'geojson';

	const assets = projectAssetsQuery(() => projectStore.id);
	const assetsFailure = lastFailure(assets);
	const items = $derived(assets.data?.items ?? []);

	type AssetSource = NonNullable<AssetItem['source']>;
	type SourceGroup = {
		key: string;
		title: string;
		slot: string | null;
		provider: string | null;
		role: string;
		source: AssetSource | null;
		files: AssetItem[];
		bytes: number;
		/** First file that recorded a footprint — one per source is enough. */
		located: AssetItem | null;
	};

	// The AOI first, then what is measured on it, then what is derived. Unknown
	// roles sort last (rankIn's contract).
	const ROLE_ORDER = [
		'region',
		'population',
		'osm',
		'gtfs',
		'reference_benchmark',
		'custom'
	] as const;

	const groups = $derived.by<SourceGroup[]>(() => {
		// ponytail: linear scan per item — one row per configured source slot, so
		// this is a handful of comparisons. Index it if the inventory ever grows.
		const built: SourceGroup[] = [];
		for (const item of items) {
			// Rows with no source identity can't be merged with anything, so each
			// stands alone under its own id.
			const key = item.source?.slot ?? item.source_slot ?? item.id;
			let group = built.find((g) => g.key === key);
			if (!group) {
				group = {
					key,
					title: item.title ?? item.source_slot ?? item.file_name,
					slot: item.source?.slot ?? item.source_slot ?? null,
					provider: item.provider ?? null,
					role: item.source?.integration_role ?? 'custom',
					source: item.source ?? null,
					files: [],
					bytes: 0,
					located: null
				};
				built.push(group);
			}
			group.files.push(item);
			group.bytes += item.size_bytes ?? 0;
			if (group.located === null && isValidBbox(item.spatial?.bbox)) group.located = item;
		}
		return built.sort((a, b) => rankIn(ROLE_ORDER, a.role) - rankIn(ROLE_ORDER, b.role));
	});

	/** A satellite dataset and what was read from it. A scene is read by window
	 *  from the provider, so there is no file to list: the reads are the card. */
	/** `scenes`: null for a dataset that is not read by scene (a climate, a map of
	 *  zones); its card then shows the release that was read. */
	type DatasetGroup = { key: string; title: string; reads: AssetRead[]; scenes: number | null };
	const datasets = $derived.by<DatasetGroup[]>(() => {
		const built: DatasetGroup[] = [];
		for (const read of assets.data?.reads ?? []) {
			let group = built.find((g) => g.title === read.dataset);
			if (!group) {
				group = { key: `dataset:${read.dataset}`, title: read.dataset, reads: [], scenes: null };
				built.push(group);
			}
			group.reads.push(read);
			if (read.scenes_found != null) group.scenes = (group.scenes ?? 0) + read.scenes_found;
		}
		return built;
	});
	const total = $derived(groups.length + datasets.length);

	let search = $state('');
	const query = $derived(search.trim().toLowerCase());
	const visibleDatasets = $derived(
		datasets.filter((group) =>
			[group.title, ...group.reads.flatMap((r) => [r.provider, r.license, layerName(r.layer)])]
				.join(' ')
				.toLowerCase()
				.includes(query)
		)
	);
	const visible = $derived.by(() => {
		if (!query) return groups;
		return groups.filter((group) =>
			[
				group.title,
				group.provider,
				group.slot,
				group.role,
				group.files.map((f) => f.file_name).join(' '),
				group.files[0]?.license,
				group.source?.citations.join(' ')
			]
				.filter(Boolean)
				.join(' ')
				.toLowerCase()
				.includes(query)
		);
	});

	let openKey = $state<string | null>(null);

	// Freshness: colour carries "needs a look", the label carries which.
	const FRESHNESS: Record<string, { condition: Condition; label: string }> = {
		current: { condition: 'ok', label: 'Up to date' },
		due: { condition: 'attention', label: 'Update due' },
		upstream_changed: { condition: 'attention', label: 'New version upstream' },
		unknown: { condition: 'none', label: 'No cadence declared' }
	};

	function coverageSpan(source: AssetSource | null): string {
		if (!source?.coverage_temporal_from && !source?.coverage_temporal_to) return '—';
		// Calendar dates, not instants: `1975-01-01` is a day, and parsing it as an
		// instant renders the previous one west of Greenwich.
		return `${formatCalendarDate(source?.coverage_temporal_from)} – ${formatCalendarDate(source?.coverage_temporal_to)}`;
	}

	/** Six decimals ≈ 0.1 m — past that a footprint is noise, and loader-supplied
	 *  bboxes (OSM's `aoi_bbox`) arrive at full float precision. */
	function fmtBbox(bbox: [number, number, number, number]): string {
		return bbox.map((v) => Number(v.toFixed(6))).join(', ');
	}

	function bboxRing(bbox: [number, number, number, number]): GeoJSON.Geometry {
		const [w, s, e, n] = bbox;
		return {
			type: 'Polygon',
			coordinates: [
				[
					[w, s],
					[e, s],
					[e, n],
					[w, n],
					[w, s]
				]
			]
		};
	}

	let copiedKey = $state<string | null>(null);
	async function copy(text: string, key: string) {
		await navigator.clipboard?.writeText(text);
		copiedKey = key;
		setTimeout(() => (copiedKey = null), 1500);
	}
</script>

<svelte:head><title>GHSCI — Data</title></svelte:head>

<div class="mx-auto flex max-w-6xl flex-col gap-6 px-6 py-8">
	<header>
		<h1 class="text-2xl font-semibold tracking-tight">Data and saved snapshots</h1>
		<p class="text-muted-foreground mt-1 text-sm">
			Sources, provenance, licenses, coverage, and retrieval history for this project.
		</p>
	</header>

	{#if assets.isPending && !assetsFailure.current}
		<LoadingState size="inline" message="Loading the data inventory…" />
	{:else if assetsFailure.current}
		<InlineMessage
			variant="error"
			title="Could not load the data inventory."
			description={problemMessage(assetsFailure.current, '')}
		/>
	{:else if total === 0}
		<InlineMessage
			variant="info"
			title="Nothing ingested yet."
			description="Run the workflow and every source file the pipeline reads will be inventoried here."
			actionHref={projectPath(projectStore.id, 'analysis')}
			actionLabel="Analysis"
		/>
	{:else}
		<CitySnapshots projectId={projectStore.id} />

		<Input
			bind:value={search}
			placeholder="Search sources, files, providers, licenses…"
			aria-label="Search sources"
			class="max-w-sm"
		/>

		<p class="text-muted-foreground text-sm" role="status" aria-live="polite">
			<span class="text-foreground font-semibold tabular-nums">
				{visible.length + visibleDatasets.length}
			</span>
			of {total}
			{total === 1 ? 'source' : 'sources'}
		</p>

		<!-- Announced once for the whole page: a per-button live region would make
			 every card a landmark for a transient confirmation. -->
		<p class="sr-only" role="status" aria-live="polite">{copiedKey ? 'Copied' : ''}</p>

		{#if visible.length + visibleDatasets.length === 0}
			<InlineMessage variant="info" title="No source matches that search." />
		{/if}

		<div class="flex flex-col gap-3">
			{#each visible as group (group.key)}
				{@const open = openKey === group.key}
				{@const fresh = FRESHNESS[group.source?.freshness ?? 'unknown']}
				{@const spatial = group.located?.spatial ?? null}
				<FamilyCard collapsed={!open} onToggle={() => (openKey = open ? null : group.key)}>
					{#snippet header()}
						<div class="flex min-w-0 flex-1 flex-wrap items-center gap-x-3 gap-y-1">
							<h2 class="min-w-0 truncate font-semibold leading-tight">{group.title}</h2>
							{#if group.slot}
								<span
									class="bg-muted text-muted-foreground shrink-0 rounded px-1.5 py-0.5 font-mono text-2xs"
								>
									{group.slot}
								</span>
							{/if}
							<span
								class={cn(
									'flex shrink-0 items-center gap-1.5 text-xs',
									conditionTextClass(fresh.condition)
								)}
							>
								<span class={cn('size-1.5 rounded-full', conditionDotClass(fresh.condition))}
								></span>
								{fresh.label}
							</span>
						</div>
						<div class="text-muted-foreground shrink-0 text-right text-xs">
							<div class="text-foreground text-sm font-medium tabular-nums">
								{formatBytes(group.bytes)}
							</div>
							{group.files.length}
							{group.files.length === 1 ? 'file' : 'files'}
						</div>
					{/snippet}

					<div class="flex flex-col gap-5 p-4">
						<dl class="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-3">
							<div class="min-w-0">
								<dt class="text-muted-foreground text-2xs font-medium tracking-wide uppercase">
									Provider
								</dt>
								<dd class="mt-0.5 truncate text-sm">{group.provider ?? '—'}</dd>
							</div>
							<div class="min-w-0">
								<dt class="text-muted-foreground text-2xs font-medium tracking-wide uppercase">
									License
								</dt>
								<dd class="mt-0.5 truncate text-sm" title={group.files[0]?.attribution ?? ''}>
									{#if group.files[0]?.license}
										{@const license = group.files[0].license}
										{#if license.startsWith('http')}
											<a
												href={license}
												target="_blank"
												rel="noreferrer"
												class="text-foreground inline-flex items-center gap-1 underline underline-offset-2"
											>
												License <ExternalLink class="size-3" />
											</a>
										{:else}
											<!-- Not linked out: license values are SPDX-preferred but not
													 SPDX-guaranteed (`ODbL` vs `ODbL-1.0`), so a generated
													 spdx.org link would 404 on some of them. -->
											<span class="font-mono text-xs">{license}</span>
										{/if}
									{:else}
										<span class="text-muted-foreground">—</span>
									{/if}
								</dd>
							</div>
							<div class="min-w-0">
								<dt class="text-muted-foreground text-2xs font-medium tracking-wide uppercase">
									Retrieved
								</dt>
								<dd class="mt-0.5 text-sm tabular-nums">
									{formatDateTime(group.files[0]?.retrieved_at)}
								</dd>
							</div>
							<div class="min-w-0">
								<dt class="text-muted-foreground text-2xs font-medium tracking-wide uppercase">
									Coverage
								</dt>
								<dd class="mt-0.5 truncate text-sm">
									{group.source?.coverage_spatial ?? '—'}
								</dd>
							</div>
							<div class="min-w-0">
								<dt class="text-muted-foreground text-2xs font-medium tracking-wide uppercase">
									Years
								</dt>
								<dd class="mt-0.5 truncate text-sm tabular-nums">
									{coverageSpan(group.source)}
								</dd>
							</div>
							{#if group.files[0]?.vintage}
								{@const vintage = group.files[0].vintage}
								<div class="min-w-0">
									<dt class="text-muted-foreground text-2xs font-medium tracking-wide uppercase">
										Vintage used
									</dt>
									<dd
										class="mt-0.5 truncate text-sm tabular-nums"
										title={vintage.warnings.join('\n')}
									>
										{formatVintage(vintage, projectStore.config.target_year)}
									</dd>
								</div>
							{/if}
							<div class="min-w-0">
								<dt class="text-muted-foreground text-2xs font-medium tracking-wide uppercase">
									Update cadence
								</dt>
								<dd class="mt-0.5 truncate text-sm">
									{group.source?.expected_update_frequency ?? '—'}
								</dd>
							</div>
							<div class="min-w-0">
								<dt class="text-muted-foreground text-2xs font-medium tracking-wide uppercase">
									CRS
								</dt>
								<dd class="mt-0.5 truncate font-mono text-xs" title={spatial?.crs ?? ''}>
									{spatial?.crs ?? '—'}
								</dd>
							</div>
							<div class="min-w-0">
								<dt class="text-muted-foreground text-2xs font-medium tracking-wide uppercase">
									Resolution
								</dt>
								<dd class="mt-0.5 truncate text-sm tabular-nums">
									{spatial?.resolution ?? '—'}{#if spatial?.gsd}
										<span class="text-muted-foreground"> (~{spatial.gsd} m)</span>
									{/if}
								</dd>
							</div>
							<div class="min-w-0">
								<dt class="text-muted-foreground text-2xs font-medium tracking-wide uppercase">
									Version
								</dt>
								<dd class="mt-0.5 truncate font-mono text-xs">
									{group.source?.upstream_version ?? '—'}
								</dd>
							</div>
							<!-- The extent in numbers, not only on the map: WCAG 2.1 AA wants a
									 non-map reading of map data, and a bbox is copy-pasteable. -->
							<div class="col-span-2 min-w-0 sm:col-span-3">
								<dt class="text-muted-foreground text-2xs font-medium tracking-wide uppercase">
									Extent (WGS 84)
								</dt>
								<dd class="mt-0.5 font-mono text-xs tabular-nums">
									{spatial?.bbox ? fmtBbox(spatial.bbox) : '—'}
								</dd>
							</div>
						</dl>

						{#if isValidBbox(spatial?.bbox)}
							<!-- Only ever one of these mounted: the accordion guarantees one open
									 card, so one map and one WebGL context. -->
							<MapPreview
								regionGeometry={bboxRing(spatial.bbox)}
								bbox={spatial.bbox}
								interactive={false}
								fit={{ padding: 24, maxZoom: 11 }}
								class="min-h-0 h-48 overflow-hidden rounded-lg border"
							/>
						{/if}

						{#if group.source?.citations.length || group.source?.source_url || group.source?.methodology_url}
							<div class="flex flex-col gap-2">
								<h3 class="text-muted-foreground text-2xs font-medium tracking-wide uppercase">
									Cite this source
								</h3>
								{#each group.source.citations as citation, i (citation)}
									<div class="flex items-start gap-2">
										<p class="text-muted-foreground min-w-0 flex-1 text-xs leading-relaxed">
											{citation}
										</p>
										<button
											type="button"
											class="text-muted-foreground hover:text-accent-foreground shrink-0"
											aria-label={`Copy citation for ${group.title}`}
											title="Copy citation"
											onclick={() => copy(citation, `${group.key}:cite:${i}`)}
										>
											{#if copiedKey === `${group.key}:cite:${i}`}
												<Check class="size-3.5 text-emerald-500" />
											{:else}
												<Copy class="size-3.5" />
											{/if}
										</button>
									</div>
								{/each}
								<div class="flex flex-wrap gap-4 text-xs">
									{#if group.source.source_url}
										<a
											href={group.source.source_url}
											target="_blank"
											rel="noreferrer"
											class="text-foreground inline-flex items-center gap-1 underline underline-offset-2"
										>
											Source <ExternalLink class="size-3" />
										</a>
									{/if}
									{#if group.source.methodology_url}
										<a
											href={group.source.methodology_url}
											target="_blank"
											rel="noreferrer"
											class="text-foreground inline-flex items-center gap-1 underline underline-offset-2"
										>
											Methodology <ExternalLink class="size-3" />
										</a>
									{/if}
								</div>
							</div>
						{/if}

						{#if group.files[0]?.ingest}
							{@const ingest = group.files[0].ingest}
							<p class="text-muted-foreground text-xs">
								Ingest {ingest.status}
								{#if ingest.completed_at}· {formatDateTime(ingest.completed_at)}{/if}
								· code {ingest.code_version}
							</p>
						{/if}

						<div class="flex flex-col gap-1">
							<h3 class="text-muted-foreground text-2xs font-medium tracking-wide uppercase">
								Files
							</h3>
							<ul class="space-y-1">
								{#each group.files as file (file.id)}
									<li
										class="group hover:bg-accent focus-within:bg-accent flex items-center gap-3 rounded-md px-1.5 py-1.5 text-sm transition-colors"
									>
										<span
											class="text-foreground min-w-0 flex-1 truncate font-mono text-xs"
											title={file.file_name}
										>
											{file.file_name}
										</span>
										<span class="text-muted-foreground shrink-0 text-xs">{file.format}</span>
										<span class="text-muted-foreground shrink-0 font-mono text-xs tabular-nums">
											{formatBytes(file.size_bytes)}
										</span>
										<!-- Slot always reserved so revealing the action never shifts the row. -->
										<span
											class="shrink-0 opacity-0 group-focus-within:opacity-100 group-hover:opacity-100"
										>
											{#if file.sha256}
												<button
													type="button"
													class="text-muted-foreground hover:text-accent-foreground inline-flex items-center gap-1 font-mono text-xs"
													aria-label={`Copy SHA-256 for ${file.file_name}`}
													title={`SHA-256 ${file.sha256}`}
													onclick={() => copy(file.sha256!, `${file.id}:sha`)}
												>
													{file.sha256.slice(0, 12)}…
													{#if copiedKey === `${file.id}:sha`}
														<Check class="size-3 text-emerald-500" />
													{:else}
														<Copy class="size-3" />
													{/if}
												</button>
											{/if}
										</span>
									</li>
								{/each}
							</ul>
						</div>
					</div>
				</FamilyCard>
			{/each}

			{#each visibleDatasets as group (group.key)}
				{@const open = openKey === group.key}
				{@const first = group.reads[0]}
				<FamilyCard collapsed={!open} onToggle={() => (openKey = open ? null : group.key)}>
					{#snippet header()}
						<div class="flex min-w-0 flex-1 flex-wrap items-center gap-x-3 gap-y-1">
							<h2 class="min-w-0 truncate font-semibold leading-tight">{group.title}</h2>
						</div>
						<div class="text-muted-foreground shrink-0 text-right text-xs">
							{#if group.scenes !== null || first.release}
								<div class="text-foreground text-sm font-medium tabular-nums">
									{group.scenes === null
										? first.release
										: m.data_read_scenes({ count: group.scenes })}
								</div>
							{/if}
							{m.data_read_layers({ count: group.reads.length })}
						</div>
					{/snippet}

					<div class="flex flex-col gap-5 p-4">
						<dl class="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-3">
							<div class="min-w-0">
								<dt class="text-muted-foreground text-2xs font-medium tracking-wide uppercase">
									{m.data_read_provider()}
								</dt>
								<dd class="mt-0.5 text-sm">{first.provider}</dd>
							</div>
							<div class="min-w-0">
								<dt class="text-muted-foreground text-2xs font-medium tracking-wide uppercase">
									{m.data_read_license()}
								</dt>
								<dd class="mt-0.5 text-sm">{first.license}</dd>
							</div>
							<div class="min-w-0">
								<dt class="text-muted-foreground text-2xs font-medium tracking-wide uppercase">
									{m.data_read_attribution()}
								</dt>
								<dd class="mt-0.5 text-sm">{first.attribution}</dd>
							</div>
						</dl>

						<div class="flex flex-col gap-1">
							<h3 class="text-muted-foreground text-2xs font-medium tracking-wide uppercase">
								{m.data_read_for()}
							</h3>
							<ul class="space-y-1">
								{#each group.reads as read (read.layer)}
									<li class="flex flex-wrap items-baseline gap-x-3 gap-y-0.5 text-sm">
										<span class="min-w-0 font-medium">{layerName(read.layer)}</span>
										{#if read.period_from}
											<span class="text-muted-foreground text-xs tabular-nums">
												{formatCalendarDate(read.period_from)} – {formatCalendarDate(
													read.period_to
												)}
											</span>
										{/if}
										{#if read.scenes_found != null}
											<span class="text-muted-foreground text-xs tabular-nums">
												{#if read.scenes_found === 0}
													{m.data_read_no_scene()}
												{:else}
													{m.data_read_scenes({ count: read.scenes_found })}
												{/if}
											</span>
										{:else if read.release}
											<span class="text-muted-foreground text-xs tabular-nums">{read.release}</span>
										{/if}
										{#if read.ingest?.completed_at}
											<span class="text-muted-foreground text-xs tabular-nums">
												{m.data_read_when({ when: formatDateTime(read.ingest.completed_at) })}
											</span>
										{/if}
									</li>
								{/each}
							</ul>
							{#if group.scenes !== null}
								<p class="text-muted-foreground text-xs">
									{m.data_read_note()}
								</p>
							{/if}
						</div>

						<div class="flex flex-wrap gap-4 text-xs">
							<a
								href={first.source_url}
								target="_blank"
								rel="noreferrer"
								class="text-foreground inline-flex items-center gap-1 underline underline-offset-2"
							>
								{m.data_read_dataset()}
								<ExternalLink class="size-3" />
							</a>
						</div>
					</div>
				</FamilyCard>
			{/each}
		</div>
	{/if}
</div>
