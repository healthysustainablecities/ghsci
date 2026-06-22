<script lang="ts">
	import { page } from '$app/state';
	import { goto, replaceState } from '$app/navigation';
	import { api } from '$lib/api/client';
	import { queryKeys } from '$lib/api/queryKeys';
	import { analysisStateQuery, resultsViewable } from '$lib/api/analysis';
	import { catalogEnumsQuery, regionPreviewQuery, type RegionInput } from '$lib/api/queries';
	import { layersManifestQuery } from '$lib/api/layers';
	import { projectIndicatorsQuery } from '$lib/api/indicators';
	import { problemMessage } from '$lib/api/submit';
	import ProjectHomeHeader, {
		type ProjectHomeMetaChip
	} from '$lib/components/project/home/ProjectHomeHeader.svelte';
	import ProjectReadinessBanner from '$lib/components/project/home/ProjectReadinessBanner.svelte';
	import ProjectRegionPreview from '$lib/components/project/home/ProjectRegionPreview.svelte';
	import ProjectStatusCards from '$lib/components/project/home/ProjectStatusCards.svelte';
	import ProjectSelector from '$lib/components/project/ProjectSelector.svelte';
	import GettingStartedChecklist from '$lib/components/onboarding/GettingStartedChecklist.svelte';
	import { computeSignals } from '$lib/onboarding/signals';
	import { InlineMessage } from '$lib/components/ui/inline-message';
	import { getProjectReadiness } from '$lib/settings/readiness';
	import { projectStore, type ProjectCreateInput } from '$lib/stores/project.svelte';
	import { topbar } from '$lib/stores/topbar.svelte';
	import { CalendarDays, Globe2, MapPin } from '@lucide/svelte';
	import { useQueryClient } from '@tanstack/svelte-query';

	// Show the picker when no project is open, or on an explicit "Switch".
	let browsing = $state(false);
	let projectSelectorMode = $state<'switch' | 'create'>('switch');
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

	// The top bar lands here with an explicit project-management intent. Consume
	// the one-shot param so a reload doesn't re-open the picker.
	$effect(() => {
		if (page.url.searchParams.has('new-project')) {
			projectSelectorMode = 'create';
			browsing = true;
			replaceState('/', {});
		} else if (page.url.searchParams.has('projects')) {
			projectSelectorMode = 'switch';
			browsing = true;
			replaceState('/', {});
		}
	});

	const queryClient = useQueryClient();

	// --- Project overview status (shown when a project is open) ------------------
	const projectId = () => projectStore.id;
	const manifest = layersManifestQuery(projectId);
	const listing = projectIndicatorsQuery(projectId);
	const analysisState = analysisStateQuery(projectId);

	const cfg = $derived(projectStore.config);
	const readiness = $derived(getProjectReadiness(cfg));
	// Onboarding checklist signals — pure compute over already-resolved query
	// state (R2); reactivity flows through this $derived, not from inside the
	// pure selector.
	const onboardingSignals = $derived(
		computeSignals({
			config: cfg,
			analysis: analysisState.data,
			indicators: listing.data?.items,
			loading: analysisState.isLoading
		})
	);
	const m = $derived(manifest.data);
	const analysis = $derived(analysisState.data);
	// Count computed indicators (one row per catalog item).
	const indicatorItems = $derived(listing.data?.items ?? []);
	const computed = $derived(indicatorItems.filter((i) => i.computed).length);
	const total = $derived(indicatorItems.length);
	const indicatorPct = $derived(total ? Math.round((computed / total) * 100) : 0);
	// Results are reachable only when current AND renderable — same predicate the
	// nav gate and the Results route use, so the dashboard link can't disagree.
	const resultsReady = $derived(resultsViewable(indicatorItems, analysis));

	const countryCode = $derived(cfg.country?.code || cfg.region.country_code || '');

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

	function previewableRegion(region: RegionInput | null): boolean {
		if (!region) return false;
		if (region.kind === 'bounds') return Array.isArray(region.bbox) && region.bbox.length === 4;
		if (region.kind === 'place') {
			return !!region.query && !!region.osm_type && typeof region.osm_id === 'number';
		}
		if (region.kind === 'wkt') return !!region.wkt;
		if (region.kind === 'geojson') return region.geojson != null;
		if (region.kind === 'file') return !!region.path;
		return false;
	}

	const dashboardRegion = $derived(previewableRegion(cfg.region) ? cfg.region : null);
	const hasRegion = $derived(dashboardRegion != null);
	const regionPreview = regionPreviewQuery(() => dashboardRegion);
	const previewData = $derived(regionPreview.data);
	const previewGeometry = $derived(
		(previewData?.geometry_geojson as GeoJSON.Geometry | null) ?? null
	);
	const previewBufferGeometry = $derived(
		(previewData?.buffer_geojson as GeoJSON.Geometry | null) ?? null
	);
	const previewBbox = $derived(previewData?.bbox ?? null);
	const previewLoading = $derived(regionPreview.isFetching);

	// Map-data build status → a coloured badge + a short subtitle.
	const dataBadge = $derived.by(() => {
		if (!analysis) return { label: 'Checking…', dot: 'bg-muted-foreground' };
		if (analysis.map_layers.status === 'running')
			return { label: 'Building…', dot: 'bg-amber-500' };
		switch (analysis.map_layers.status) {
			case 'current':
				return { label: 'Current', dot: 'bg-emerald-500' };
			case 'stale':
			case 'incomplete':
				return { label: 'Needs update', dot: 'bg-amber-500' };
			case 'failed':
				return { label: 'Update failed', dot: 'bg-destructive' };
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
		analysis?.map_layers.status !== 'current'
			? 'Compute indicators to prepare inputs'
			: computed === 0
				? 'Compute indicators'
				: computed === total
					? 'All computed'
					: `${total - computed} remaining`
	);
	const metaChips = $derived<ProjectHomeMetaChip[]>([
		{ label: regionLabel, icon: MapPin },
		...(countryCode ? [{ label: countryCode, icon: Globe2, mono: true }] : []),
		{ label: String(cfg.target_year), icon: CalendarDays, mono: true }
	]);
	const mapStatus = $derived({
		href: hasRegion ? '/explore' : '/settings/region',
		status: hasRegion ? dataBadge.label : 'Study area required',
		statusDot: hasRegion ? dataBadge.dot : 'bg-amber-500',
		detail: hasRegion ? dataSubtitle : 'Define a region before building map layers',
		actionLabel: !hasRegion
			? 'Define region'
			: analysis?.map_layers.status === 'running'
				? 'View update'
				: analysis?.map_layers.status === 'missing'
					? 'Build layers'
					: analysis?.map_layers.status === 'stale' ||
						  analysis?.map_layers.status === 'incomplete' ||
						  analysis?.map_layers.status === 'failed'
						? 'Update layers'
						: 'Open map'
	});
	const indicatorStatus = $derived({
		href: !hasRegion ? '/settings/region' : resultsReady ? '/results' : '/indicators',
		status: analysis?.indicators.status === 'stale' ? 'Needs update' : undefined,
		statusDot: analysis?.indicators.status === 'stale' ? 'bg-amber-500' : undefined,
		value:
			!hasRegion || analysis?.indicators.status !== 'current'
				? undefined
				: `${computed} / ${total || '—'}`,
		detail: !hasRegion
			? 'Study area required first'
			: analysis?.indicators.status !== 'current'
				? 'Compute indicators to get current results'
				: indicatorSubtitle,
		actionLabel: !hasRegion
			? 'Define region'
			: resultsReady
				? 'View results'
				: 'Compute indicators',
		progress: indicatorPct
	});

	// Each handler awaits the store and closes the selector ONLY on success; on
	// failure it keeps the selector open and surfaces the reason (the previous
	// project, if any, stays active untouched).
	async function openProject(id: string, identity: { name: string; codename: string }) {
		selectorError = null;
		const res = await projectStore.open(id, identity);
		if (res.ok) browsing = false;
		else selectorError = res.message;
	}

	async function createProject(input: ProjectCreateInput) {
		selectorError = null;
		const res = await projectStore.create(input);
		if (res.ok) {
			await queryClient.invalidateQueries({ queryKey: queryKeys.projects() });
			browsing = false;
			await goto('/settings/region?onboarding=1');
		} else selectorError = res.message;
	}

	// Find-or-create: pass the existing example identity (the selector knows it) so
	// we reuse the row instead of minting a duplicate. Idempotent in the store.
	async function openExample(existing?: { id: string; name: string; codename: string }) {
		selectorError = null;
		const res = await projectStore.ensureExampleProject(existing);
		if (res.ok) {
			await queryClient.invalidateQueries({ queryKey: queryKeys.projects() });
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
		await queryClient.invalidateQueries({ queryKey: queryKeys.projects() });
	}
</script>

<svelte:head><title>GHSCI — Dashboard</title></svelte:head>

{#if !projectStore.id || browsing}
	<ProjectSelector
		currentId={projectStore.id}
		initialMode={projectSelectorMode}
		error={selectorError}
		onOpenProject={openProject}
		onCreateProject={createProject}
		onOpenExample={openExample}
		onDeleteProject={deleteProject}
	/>
{:else}
	<main class="mx-auto max-w-5xl space-y-6 px-6 py-10">
		<div class="space-y-5">
			<ProjectHomeHeader
				name={cfg.name}
				description={cfg.description}
				meta={metaChips}
				settingsHref={readiness.complete ? '/settings/general' : readiness.firstMissingHref}
				onswitch={() => {
					selectorError = null;
					projectSelectorMode = 'switch';
					browsing = true;
				}}
			>
				{#if dashboardRegion || previewLoading}
					<ProjectRegionPreview
						regionGeometry={previewGeometry}
						bufferGeometry={previewBufferGeometry}
						bbox={previewBbox}
						loading={previewLoading}
					/>
				{/if}
			</ProjectHomeHeader>
			{#if !hasRegion}
				<InlineMessage
					variant="warning"
					title="Study area required"
					description="Define the project region before building map layers or computing indicators."
					actionHref="/settings/region"
					actionLabel="Define region"
				/>
			{:else}
				<ProjectReadinessBanner {readiness} />
			{/if}
		</div>

		<ProjectStatusCards {mapStatus} {indicatorStatus} />

		<GettingStartedChecklist signals={onboardingSignals} />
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
