<script lang="ts">
	import { page } from '$app/state';
	import { replaceState } from '$app/navigation';
	import { api } from '$lib/api/client';
	import { catalogEnumsQuery } from '$lib/api/queries';
	import { layersManifestQuery } from '$lib/api/layers';
	import { projectIndicatorsQuery } from '$lib/api/indicators';
	import { buildLogicalIndicators } from '$lib/components/indicators/logical';
	import { problemMessage } from '$lib/api/submit';
	import ProjectSelector from '$lib/components/project/ProjectSelector.svelte';
	import { projectStore } from '$lib/stores/project.svelte';
	import { topbar } from '$lib/stores/topbar.svelte';
	import { Map, Calculator, Database, MapPin, ArrowRight } from '@lucide/svelte';
	import { useQueryClient } from '@tanstack/svelte-query';

	// Show the picker when no project is open, or on an explicit "Switch".
	let browsing = $state(false);
	// Surfaces a failed delete (e.g. 409 while a run is in flight).
	let deleteError = $state<string | null>(null);
	// Surfaces a failed open/create in the selector (e.g. backend unreachable) so a
	// failed open keeps the selector open with a reason instead of silently
	// dropping you onto a blank project.
	let selectorError = $state<string | null>(null);

	// Warm the catalog-enums cache so the config forms load instantly later (the
	// section nav + API/preferences chrome now live in the app top bar).
	catalogEnumsQuery();

	// No top-bar action on the dashboard — clear any left by the previous route.
	$effect(() => {
		topbar.clear();
	});

	// The top bar's "All projects…" lands here with `?projects` to open the project
	// manager directly (instead of the active-project overview). Consume the
	// one-shot param so a reload doesn't re-open the picker.
	$effect(() => {
		if (page.url.searchParams.has('projects')) {
			browsing = true;
			replaceState('/', {});
		}
	});

	const queryClient = useQueryClient();

	// --- Project overview status (shown when a project is open) ------------------
	const projectId = () => projectStore.id;
	const manifest = layersManifestQuery(projectId);
	const listing = projectIndicatorsQuery(projectId);

	const cfg = $derived(projectStore.config);
	const m = $derived(manifest.data);
	// Match the Indicators page: count LOGICAL indicators (modern↔legacy formula
	// pairs collapse to one row), not the raw catalog (which counts both variants).
	const logical = $derived(buildLogicalIndicators(listing.data?.items ?? []));
	const computed = $derived(logical.filter((l) => l.primary.computed).length);
	const total = $derived(logical.length);
	const indicatorPct = $derived(total ? Math.round((computed / total) * 100) : 0);

	const countryCode = $derived(cfg.country?.code || cfg.region.country_code || '');
	const gtfsCount = $derived(cfg.sources.gtfs?.length ?? 0);

	// Human-readable population dataset (the stored preset slug is cryptic).
	const populationLabel = $derived.by(() => {
		const pop = cfg.sources.population;
		const provider = (pop.params?.fetch as { provider?: string } | undefined)?.provider;
		if (provider === 'ghsl' || pop.preset === 'ghsl_ghs_pop_r2023a') return 'GHSL GHS-POP (~90 m)';
		if (provider === 'worldpop' || pop.preset === 'worldpop_r2025a') return 'WorldPop (100 m)';
		if (pop.preset === 'ghs_pop_2023a') {
			const f = pop.params?.original_filename as string | undefined;
			return f ? `Uploaded raster (${f})` : 'GHSL GHS-POP (uploaded)';
		}
		return pop.preset || 'population raster';
	});

	function regionKindLabel(kind: string): string {
		const labels: Record<string, string> = {
			bounds: 'Bounding box',
			place: 'Place',
			file: 'Boundary file',
			wkt: 'WKT geometry',
			geojson: 'GeoJSON'
		};
		return labels[kind] ?? kind;
	}
	const regionLabel = $derived(cfg.region.query || regionKindLabel(cfg.region.kind));

	// Map-data build status → a coloured badge + a short subtitle.
	const dataBadge = $derived.by(() => {
		if (!m) return { label: 'Checking…', dot: 'bg-muted-foreground' };
		if (m.pipeline_running || m.data_state === 'building')
			return { label: 'Building…', dot: 'bg-amber-500' };
		switch (m.data_state) {
			case 'fresh':
				return { label: 'Up to date', dot: 'bg-emerald-500' };
			case 'stale':
			case 'incomplete':
				return { label: 'Needs rebuild', dot: 'bg-amber-500' };
			case 'failed':
				return { label: 'Build failed', dot: 'bg-destructive' };
			default:
				return { label: 'Not built', dot: 'bg-muted-foreground' };
		}
	});
	const dataSubtitle = $derived(
		m?.has_data
			? `${m.layers.length} map layer${m.layers.length === 1 ? '' : 's'}`
			: 'Open Explore to build the map'
	);
	const indicatorSubtitle = $derived(
		!listing.data?.ingested
			? 'Build the map data first'
			: computed === 0
				? 'Run Compute indicators'
				: computed === total
					? 'All computed'
					: `${total - computed} remaining`
	);

	// Each handler awaits the store and closes the selector ONLY on success; on
	// failure it keeps the selector open and surfaces the reason (the previous
	// project, if any, stays active untouched).
	async function openProject(id: string, identity: { name: string; codename: string }) {
		selectorError = null;
		const res = await projectStore.open(id, identity);
		if (res.ok) browsing = false;
		else selectorError = res.message;
	}

	async function createProject(name: string) {
		selectorError = null;
		const res = await projectStore.create(name);
		if (res.ok) {
			await queryClient.invalidateQueries({ queryKey: ['projects'] });
			browsing = false;
		} else selectorError = res.message;
	}

	// Find-or-create: pass the existing example identity (the selector knows it) so
	// we reuse the row instead of minting a duplicate. Idempotent in the store.
	async function openExample(existing?: { id: string; name: string; codename: string }) {
		selectorError = null;
		const res = await projectStore.ensureExampleProject(existing);
		if (res.ok) {
			await queryClient.invalidateQueries({ queryKey: ['projects'] });
			browsing = false;
		} else selectorError = res.message;
	}

	async function deleteProject(id: string, name: string) {
		deleteError = null;
		const { error } = await api.DELETE('/api/v1/projects/{project_id}', {
			params: { path: { project_id: id } }
		});
		if (error) {
			deleteError = problemMessage(error, `Could not delete “${name}”.`);
			return;
		}
		// If the deleted project was open, drop back to the selector.
		if (projectStore.id === id) projectStore.close();
		await queryClient.invalidateQueries({ queryKey: ['projects'] });
	}
</script>

<svelte:head><title>GHSCI — Dashboard</title></svelte:head>

{#if !projectStore.id || browsing}
	<ProjectSelector
		currentId={projectStore.id}
		error={selectorError}
		onOpenProject={openProject}
		onCreateProject={createProject}
		onOpenExample={openExample}
		onDeleteProject={deleteProject}
	/>
{:else}
	<main class="mx-auto max-w-5xl space-y-8 px-6 py-12">
		<!-- Hero: project identity -->
		<header class="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
			<div class="space-y-3">
				<span class="text-xs font-semibold tracking-wider text-emerald-500 uppercase">Project</span>
				<h1 class="text-4xl font-extrabold tracking-tight">{cfg.name || 'Unnamed Project'}</h1>
				{#if cfg.description}
					<p class="text-muted-foreground max-w-2xl text-sm">{cfg.description}</p>
				{/if}
				<div class="text-muted-foreground flex flex-wrap items-center gap-x-5 gap-y-1.5 text-sm">
					<span class="inline-flex items-center gap-1.5">
						<MapPin class="size-3.5" />
						{regionLabel}
					</span>
					{#if countryCode}<span class="font-mono uppercase">{countryCode}</span>{/if}
					<span>Target year {cfg.target_year}</span>
					<span class="font-mono text-xs">{cfg.codename}</span>
				</div>
			</div>
			<button
				type="button"
				onclick={() => {
					selectorError = null;
					browsing = true;
				}}
				class="text-muted-foreground hover:text-foreground shrink-0 text-sm"
			>
				Switch project
			</button>
		</header>

		<!-- Status cards: at-a-glance pipeline state + entry points -->
		<div class="grid gap-4 sm:grid-cols-3">
			<a
				href="/explore"
				class="group bg-card hover:border-foreground/25 flex flex-col rounded-xl border p-5 transition-colors"
			>
				<div class="text-muted-foreground flex items-center justify-between text-sm font-medium">
					<span class="inline-flex items-center gap-2"><Map class="size-4" /> Map data</span>
					<ArrowRight
						class="text-muted-foreground/40 group-hover:text-foreground size-4 transition-colors"
					/>
				</div>
				<div class="mt-3 flex items-center gap-2">
					<span class={`size-2 rounded-full ${dataBadge.dot}`}></span>
					<span class="text-foreground text-sm font-semibold">{dataBadge.label}</span>
				</div>
				<p class="text-muted-foreground mt-1 text-xs">{dataSubtitle}</p>
			</a>

			<a
				href="/indicators"
				class="group bg-card hover:border-foreground/25 flex flex-col rounded-xl border p-5 transition-colors"
			>
				<div class="text-muted-foreground flex items-center justify-between text-sm font-medium">
					<span class="inline-flex items-center gap-2"
						><Calculator class="size-4" /> Indicators</span
					>
					<ArrowRight
						class="text-muted-foreground/40 group-hover:text-foreground size-4 transition-colors"
					/>
				</div>
				<div class="mt-3 flex items-baseline gap-1.5">
					<span class="text-foreground text-2xl font-bold tabular-nums">{computed}</span>
					<span class="text-muted-foreground text-sm">/ {total || '—'} computed</span>
				</div>
				<div class="bg-muted mt-2 h-1.5 w-full overflow-hidden rounded-full">
					<div
						class="h-full rounded-full bg-emerald-500 transition-all"
						style="width: {indicatorPct}%"
					></div>
				</div>
				<p class="text-muted-foreground mt-1 text-xs">{indicatorSubtitle}</p>
			</a>

			<a
				href="/data"
				class="group bg-card hover:border-foreground/25 flex flex-col rounded-xl border p-5 transition-colors"
			>
				<div class="text-muted-foreground flex items-center justify-between text-sm font-medium">
					<span class="inline-flex items-center gap-2"><Database class="size-4" /> Sources</span>
					<ArrowRight
						class="text-muted-foreground/40 group-hover:text-foreground size-4 transition-colors"
					/>
				</div>
				<dl class="mt-3 space-y-2">
					<div>
						<dt class="text-muted-foreground text-xs">Population</dt>
						<dd class="text-foreground text-sm">{populationLabel}</dd>
					</div>
					<div>
						<dt class="text-muted-foreground text-xs">Network &amp; places</dt>
						<dd class="text-foreground text-sm">OpenStreetMap</dd>
					</div>
					{#if gtfsCount}
						<div>
							<dt class="text-muted-foreground text-xs">Public transport</dt>
							<dd class="text-foreground text-sm">
								{gtfsCount} GTFS feed{gtfsCount === 1 ? '' : 's'}
							</dd>
						</div>
					{/if}
				</dl>
			</a>
		</div>

		<!-- Configuration facts -->
		<div class="bg-card rounded-xl border p-5">
			<div class="mb-3 flex items-center justify-between">
				<h2 class="text-muted-foreground text-xs font-semibold tracking-wide uppercase">
					Configuration
				</h2>
				<a href="/settings/general" class="text-muted-foreground hover:text-foreground text-xs"
					>Edit &rarr;</a
				>
			</div>
			<dl class="grid gap-x-6 gap-y-3 text-sm sm:grid-cols-2 lg:grid-cols-3">
				<div>
					<dt class="text-muted-foreground text-xs">Region</dt>
					<dd class="text-foreground font-medium">{regionLabel}</dd>
				</div>
				<div>
					<dt class="text-muted-foreground text-xs">Country</dt>
					<dd class="text-foreground font-mono font-medium uppercase">
						{countryCode || 'derived'}
					</dd>
				</div>
				<div>
					<dt class="text-muted-foreground text-xs">Target year</dt>
					<dd class="text-foreground font-medium tabular-nums">{cfg.target_year}</dd>
				</div>
				<div>
					<dt class="text-muted-foreground text-xs">Codename</dt>
					<dd class="text-foreground font-mono font-medium">{cfg.codename || 'none'}</dd>
				</div>
				<div>
					<dt class="text-muted-foreground text-xs">Metric CRS</dt>
					<dd class="text-foreground font-mono font-medium">{cfg.metric_crs?.id || 'auto'}</dd>
				</div>
				<div>
					<dt class="text-muted-foreground text-xs">Buffer</dt>
					<dd class="text-foreground font-medium tabular-nums">
						{cfg.region.buffer_m ? `${cfg.region.buffer_m} m` : 'none'}
					</dd>
				</div>
			</dl>
		</div>
	</main>
{/if}

{#if deleteError}
	<div
		class="border-destructive/40 bg-destructive/10 text-destructive fixed bottom-6 left-1/2 z-50 flex max-w-md -translate-x-1/2 items-start gap-3 rounded-xl border px-4 py-3 text-sm shadow-lg"
		role="alert"
	>
		<span class="flex-1">{deleteError}</span>
		<button
			class="text-destructive/70 hover:text-destructive font-medium"
			onclick={() => (deleteError = null)}>Dismiss</button
		>
	</div>
{/if}
