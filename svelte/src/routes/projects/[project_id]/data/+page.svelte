<script lang="ts">
	// Data: the project's raw-source inventory — every external file the
	// pipeline read or fetched at ingest time (population rasters, OSM
	// extracts, region files, GTFS feeds), with provenance (provider, license,
	// sha256, size, retrieved-at). Metadata only; exploring INGESTED data is
	// the Explore map's job.
	import { goto } from '$app/navigation';
	import { Check, Copy, ExternalLink } from '@lucide/svelte';
	import { problemMessage } from '$lib/api/submit';
	import { projectStore } from '$lib/stores/project.svelte';
	import { projectAssetsQuery } from '$lib/api/assets';
	import { projectPath } from '$lib/nav/paths';
	import { formatBytes } from '$lib/utils';
	import { LoadingState } from '$lib/components/ui/loading-state';

	// Project-scoped: with no project open, bounce to the selector. Wait for the
	// reload-resume to settle first (`resuming`) — otherwise a hard reload bounces
	// home while the store is still restoring the project's id from localStorage.
	$effect(() => {
		if (!projectStore.resuming && !projectStore.id) goto('/');
	});

	const assets = projectAssetsQuery(() => projectStore.id);
	const items = $derived(assets.data?.items ?? []);

	function fmtWhen(iso: string | null | undefined): string {
		if (!iso) return '—';
		return new Date(iso).toLocaleString();
	}

	let copied = $state<string | null>(null);
	async function copySha(sha: string) {
		await navigator.clipboard.writeText(sha);
		copied = sha;
		setTimeout(() => (copied = null), 1500);
	}
</script>

<svelte:head><title>GHSCI — Data</title></svelte:head>

<div class="mx-auto flex max-w-6xl flex-col gap-6 px-6 py-8">
	<header>
		<div>
			<h1 class="text-2xl font-semibold tracking-tight">Data inventory</h1>
			<p class="text-muted-foreground mt-1 text-sm">
				Source files, provenance, licenses, and retrieval history for this project.
			</p>
		</div>
	</header>

	{#if assets.isPending}
		<LoadingState size="inline" message="Loading the data inventory…" />
	{:else if assets.isError}
		<p class="text-destructive text-sm">
			{problemMessage(assets.error, 'Could not load the data inventory.')}
		</p>
	{:else if items.length === 0}
		<div class="bg-card text-muted-foreground rounded-lg border px-4 py-3 text-sm">
			Nothing ingested yet. Open
			<a
				href={projectPath(projectStore.id, 'analysis')}
				class="text-foreground font-medium underline">Analysis</a
			>
			to run the workflow; source files will be inventoried here.
		</div>
	{:else}
		<p class="text-muted-foreground text-sm">
			<span class="text-foreground font-semibold tabular-nums">{items.length}</span>
			source {items.length === 1 ? 'file' : 'files'} the pipeline read at ingest
		</p>

		<!-- One card per source file. A card avoids the wide-table overflow (long
			titles / hashes / license URLs) and keeps every provenance field legible
			and responsive. -->
		<div class="flex flex-col gap-3">
			{#each items as item (item.id)}
				<div class="bg-card text-card-foreground rounded-xl border shadow-sm">
					<div class="flex flex-wrap items-start justify-between gap-x-4 gap-y-2 p-4">
						<div class="min-w-0 flex-1">
							<div class="flex flex-wrap items-center gap-2">
								<h3 class="font-semibold leading-tight">{item.title ?? item.file_name}</h3>
								{#if item.source_slot}
									<span
										class="bg-muted text-muted-foreground rounded px-1.5 py-0.5 font-mono text-[11px]"
									>
										{item.source_slot}
									</span>
								{/if}
							</div>
							{#if item.provider}
								<p class="text-muted-foreground mt-0.5 text-xs">{item.provider}</p>
							{/if}
							<p
								class="text-muted-foreground mt-1.5 truncate font-mono text-xs"
								title={item.storage_uri}
							>
								{item.file_name}
							</p>
						</div>
						<div class="shrink-0 text-right">
							<div class="text-sm font-medium tabular-nums">{formatBytes(item.size_bytes)}</div>
							<div class="text-muted-foreground text-xs">{item.format}</div>
						</div>
					</div>

					<dl class="grid grid-cols-2 gap-x-4 gap-y-3 border-t px-4 py-3 sm:grid-cols-3">
						<div class="min-w-0">
							<dt class="text-muted-foreground text-[11px] font-medium tracking-wide uppercase">
								License
							</dt>
							<dd class="mt-0.5 truncate text-sm" title={item.attribution ?? ''}>
								{#if item.license}
									{#if item.license.startsWith('http')}
										<a
											href={item.license}
											target="_blank"
											rel="noreferrer"
											class="text-foreground inline-flex items-center gap-1 underline underline-offset-2"
										>
											License <ExternalLink class="size-3" />
										</a>
									{:else}
										{item.license}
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
							<dd class="mt-0.5 text-sm tabular-nums">{fmtWhen(item.retrieved_at)}</dd>
						</div>
						<div class="min-w-0">
							<dt class="text-muted-foreground text-[11px] font-medium tracking-wide uppercase">
								Integrity (SHA-256)
							</dt>
							<dd class="mt-0.5 text-sm">
								{#if item.sha256}
									<button
										class="text-muted-foreground hover:text-foreground inline-flex items-center gap-1 font-mono text-xs"
										title="Copy full SHA-256"
										onclick={() => copySha(item.sha256!)}
									>
										{item.sha256.slice(0, 16)}…
										{#if copied === item.sha256}
											<Check class="size-3 text-emerald-500" />
										{:else}
											<Copy class="size-3" />
										{/if}
									</button>
								{:else}
									<span class="text-muted-foreground">—</span>
								{/if}
							</dd>
						</div>
					</dl>
				</div>
			{/each}
		</div>
	{/if}
</div>
