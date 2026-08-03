<script lang="ts">
	// Data: the project's raw-source inventory — every external file the
	// pipeline read or fetched at ingest time (population rasters, OSM
	// extracts, region files, GTFS feeds), with provenance (provider, license,
	// citations, coverage, CRS, footprint, sha256, ingest run). Metadata only;
	// exploring INGESTED data is the Explore map's job.
	//
	// Grouped by SOURCE rather than by file, because "what data is this project
	// built on, and is it still good" is the question — the files under a source
	// are an implementation detail of one answer. One card open at a time: that
	// invariant is also what keeps a single MapPreview mounted (it owns fixed
	// map source ids, so two at once collide).
	import { goto } from '$app/navigation';
	import { Check, Copy, ExternalLink } from '@lucide/svelte';
	import { problemMessage } from '$lib/api/submit';
	import { projectStore } from '$lib/stores/project.svelte';
	import { projectAssetsQuery, type AssetItem } from '$lib/api/assets';
	import { projectPath } from '$lib/nav/paths';
	import { cn, formatBytes, rankIn } from '$lib/utils';
	import { isValidBbox } from '$lib/components/map/mapCamera';
	import { conditionDotClass, conditionTextClass } from '$lib/components/ui/status-pill';
	import type { Condition } from '$lib/workflow/vocabulary';
	import { InlineMessage } from '$lib/components/ui/inline-message';
	import { Input } from '$lib/components/ui/input';
	import { LoadingState } from '$lib/components/ui/loading-state';
	import FamilyCard from '$lib/components/indicators/FamilyCard.svelte';
	import MapPreview from '$lib/components/widgets/MapPreview.svelte';
	import type * as GeoJSON from 'geojson';

	// Project-scoped: with no project open, bounce to the selector. Wait for the
	// reload-resume to settle first (`resuming`) — otherwise a hard reload bounces
	// home while the store is still restoring the project's id from localStorage.
	$effect(() => {
		if (!projectStore.resuming && !projectStore.id) goto('/');
	});

	const assets = projectAssetsQuery(() => projectStore.id);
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

	let search = $state('');
	const visible = $derived.by(() => {
		const query = search.trim().toLowerCase();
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

	function fmtWhen(iso: string | null | undefined): string {
		if (!iso) return '—';
		return new Date(iso).toLocaleString();
	}

	function fmtDate(value: string | null | undefined): string {
		if (!value) return '—';
		// Date-only values (`1975-01-01`) parse as UTC midnight, which renders as
		// the PREVIOUS day west of Greenwich. Build a local date instead.
		const [y, m, d] = value.split('-').map(Number);
		if (!y || !m || !d) return value;
		return new Date(y, m - 1, d).toLocaleDateString(undefined, {
			year: 'numeric',
			month: 'short',
			day: 'numeric'
		});
	}

	function coverageSpan(source: AssetSource | null): string {
		if (!source?.coverage_temporal_from && !source?.coverage_temporal_to) return '—';
		return `${fmtDate(source?.coverage_temporal_from)} – ${fmtDate(source?.coverage_temporal_to)}`;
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
		<h1 class="text-2xl font-semibold tracking-tight">Data inventory</h1>
		<p class="text-muted-foreground mt-1 text-sm">
			Sources, provenance, licenses, coverage, and retrieval history for this project.
		</p>
	</header>

	{#if assets.isPending}
		<LoadingState size="inline" message="Loading the data inventory…" />
	{:else if assets.isError}
		<InlineMessage
			variant="error"
			title="Could not load the data inventory."
			description={problemMessage(assets.error, '')}
		/>
	{:else if groups.length === 0}
		<InlineMessage
			variant="info"
			title="Nothing ingested yet."
			description="Run the workflow and every source file the pipeline reads will be inventoried here."
			actionHref={projectPath(projectStore.id, 'analysis')}
			actionLabel="Analysis"
		/>
	{:else}
		<Input
			bind:value={search}
			placeholder="Search sources, files, providers, licenses…"
			aria-label="Search sources"
			class="max-w-sm"
		/>

		<p class="text-muted-foreground text-sm" role="status" aria-live="polite">
			<span class="text-foreground font-semibold tabular-nums">{visible.length}</span>
			of {groups.length}
			{groups.length === 1 ? 'source' : 'sources'}
		</p>

		<!-- Announced once for the whole page: a per-button live region would make
			 every card a landmark for a transient confirmation. -->
		<p class="sr-only" role="status" aria-live="polite">{copiedKey ? 'Copied' : ''}</p>

		{#if visible.length === 0}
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
									class="bg-muted text-muted-foreground shrink-0 rounded px-1.5 py-0.5 font-mono text-[11px]"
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
								<dt class="text-muted-foreground text-[11px] font-medium tracking-wide uppercase">
									Provider
								</dt>
								<dd class="mt-0.5 truncate text-sm">{group.provider ?? '—'}</dd>
							</div>
							<div class="min-w-0">
								<dt class="text-muted-foreground text-[11px] font-medium tracking-wide uppercase">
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
								<dt class="text-muted-foreground text-[11px] font-medium tracking-wide uppercase">
									Retrieved
								</dt>
								<dd class="mt-0.5 text-sm tabular-nums">
									{fmtWhen(group.files[0]?.retrieved_at)}
								</dd>
							</div>
							<div class="min-w-0">
								<dt class="text-muted-foreground text-[11px] font-medium tracking-wide uppercase">
									Coverage
								</dt>
								<dd class="mt-0.5 truncate text-sm">
									{group.source?.coverage_spatial ?? '—'}
								</dd>
							</div>
							<div class="min-w-0">
								<dt class="text-muted-foreground text-[11px] font-medium tracking-wide uppercase">
									Years
								</dt>
								<dd class="mt-0.5 truncate text-sm tabular-nums">
									{coverageSpan(group.source)}
								</dd>
							</div>
							<div class="min-w-0">
								<dt class="text-muted-foreground text-[11px] font-medium tracking-wide uppercase">
									Update cadence
								</dt>
								<dd class="mt-0.5 truncate text-sm">
									{group.source?.expected_update_frequency ?? '—'}
								</dd>
							</div>
							<div class="min-w-0">
								<dt class="text-muted-foreground text-[11px] font-medium tracking-wide uppercase">
									CRS
								</dt>
								<dd class="mt-0.5 truncate font-mono text-xs" title={spatial?.crs ?? ''}>
									{spatial?.crs ?? '—'}
								</dd>
							</div>
							<div class="min-w-0">
								<dt class="text-muted-foreground text-[11px] font-medium tracking-wide uppercase">
									Resolution
								</dt>
								<dd class="mt-0.5 truncate text-sm tabular-nums">
									{spatial?.resolution ?? '—'}{#if spatial?.gsd}
										<span class="text-muted-foreground"> (~{spatial.gsd} m)</span>
									{/if}
								</dd>
							</div>
							<div class="min-w-0">
								<dt class="text-muted-foreground text-[11px] font-medium tracking-wide uppercase">
									Version
								</dt>
								<dd class="mt-0.5 truncate font-mono text-xs">
									{group.source?.upstream_version ?? '—'}
								</dd>
							</div>
							<!-- The extent in numbers, not only on the map: WCAG 2.1 AA wants a
									 non-map reading of map data, and a bbox is copy-pasteable. -->
							<div class="col-span-2 min-w-0 sm:col-span-3">
								<dt class="text-muted-foreground text-[11px] font-medium tracking-wide uppercase">
									Extent (WGS 84)
								</dt>
								<dd class="mt-0.5 font-mono text-xs tabular-nums">
									{spatial?.bbox ? fmtBbox(spatial.bbox) : '—'}
								</dd>
							</div>
						</dl>

						{#if isValidBbox(spatial?.bbox)}
							<!-- Only ever one of these mounted: the accordion guarantees one open
									 card, and MapPreview owns fixed map source ids. -->
							<MapPreview
								regionGeometry={bboxRing(spatial.bbox)}
								bbox={spatial.bbox}
								interactive={false}
								attribution="compact"
								fit={{ padding: 24, maxZoom: 11 }}
								class="min-h-0 h-48 overflow-hidden rounded-lg border"
							/>
						{/if}

						{#if group.source?.citations.length || group.source?.source_url || group.source?.methodology_url}
							<div class="flex flex-col gap-2">
								<h3 class="text-muted-foreground text-[11px] font-medium tracking-wide uppercase">
									Cite this source
								</h3>
								{#each group.source.citations as citation, i (citation)}
									<div class="flex items-start gap-2">
										<p class="text-muted-foreground min-w-0 flex-1 text-xs leading-relaxed">
											{citation}
										</p>
										<button
											type="button"
											class="text-muted-foreground hover:text-foreground shrink-0"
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
								{#if ingest.completed_at}· {fmtWhen(ingest.completed_at)}{/if}
								· code {ingest.code_version}
								{#if ingest.error}
									<span class="text-destructive">· {ingest.error}</span>
								{/if}
							</p>
						{/if}

						<div class="flex flex-col gap-1">
							<h3 class="text-muted-foreground text-[11px] font-medium tracking-wide uppercase">
								Files
							</h3>
							<ul class="space-y-1">
								{#each group.files as file (file.id)}
									<li
										class="group hover:bg-muted/60 focus-within:bg-muted/60 flex items-center gap-3 rounded-md px-1.5 py-1.5 text-sm transition-colors"
									>
										<span
											class="text-foreground min-w-0 flex-1 truncate font-mono text-xs"
											title={file.storage_uri}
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
													class="text-muted-foreground hover:text-foreground inline-flex items-center gap-1 font-mono text-xs"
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
		</div>
	{/if}
</div>
