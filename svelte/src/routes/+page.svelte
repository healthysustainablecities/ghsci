<script lang="ts">
	import { page } from '$app/state';
	import { goto, replaceState } from '$app/navigation';
	import { api } from '$lib/api/client';
	import { queryKeys } from '$lib/api/queryKeys';
	import { analysisStateQuery, resultsViewable } from '$lib/api/analysis';
	import {
		catalogEnumsQuery,
		fetchProjects,
		regionPreviewQuery,
		type RegionInput
	} from '$lib/api/queries';
	import { layersManifestQuery } from '$lib/api/layers';
	import { projectIndicatorsQuery } from '$lib/api/indicators';
	import { activeRunProgress } from '$lib/api/activeRunProgress.svelte';
	import { advanceProject } from '$lib/api/advanceProject';
	import { problemMessage } from '$lib/api/submit';
	import { toast } from 'svelte-sonner';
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
	import {
		LAS_PALMAS_CODENAME,
		projectStore,
		type ProjectCreateInput
	} from '$lib/stores/project.svelte';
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
		} else if (page.url.searchParams.has('example')) {
			// The welcome dialog lands here to open the example directly (an action,
			// not a view). Consume the one-shot before opening so a reload can't
			// re-trigger it.
			replaceState('/', {});
			void openExample();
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
	// Results are reachable only when current AND renderable — same predicate the
	// nav gate and the Results route use, so the dashboard link can't disagree.
	const resultsReady = $derived(resultsViewable(indicatorItems, analysis));

	// Live run progress — the SAME binding the top-bar badge uses, so the card count
	// can never disagree with the badge. Only one run is ever in flight (sequential
	// orchestrator), so `runProg` reflects whichever stage is building/computing.
	const MAP_KINDS = new Set(['apply', 'partial_apply']);
	const IND_KINDS = new Set(['indicator_only', 'report_only']);
	const runProg = activeRunProgress(() => indicatorItems);
	// A stage is "running" if EITHER activeRun is tracking it (gives the live count) OR
	// the polled analysis state says so. The analysis signal is authoritative on a fresh
	// load: activeRun reattaches async (/runs/in-flight), so without it the card would
	// briefly flash a Build/Compute button mid-run. When only analysis knows, runProg has
	// no counts yet → show "In progress…" without a bar until they arrive.
	const mapBuilding = $derived(
		(runProg.running && MAP_KINDS.has(runProg.kind ?? '')) ||
			analysis?.map_layers.status === 'running'
	);
	const indComputing = $derived(
		(runProg.running && IND_KINDS.has(runProg.kind ?? '')) ||
			analysis?.indicators.status === 'running'
	);
	const mapCurrent = $derived(analysis?.map_layers.status === 'current');

	// Frontier action: launch the single next run (server picks apply vs compute). Both
	// the "Build map layers" and "Compute indicators" buttons route here; the cards then
	// reflect the run via `activeRun` + polling. The optimistic `activeRun.begin` flips
	// the card to the running view next frame, but a sub-frame double-click would fire
	// twice before that re-render — `launching` guards the in-flight POST.
	let launching = $state(false);
	async function advance() {
		if (launching) return;
		launching = true;
		try {
			const r = await advanceProject(projectStore.id, projectStore.config, analysis);
			if (!r.ok) toast.error(r.message);
			else if (!r.started)
				toast[r.reason === 'incomplete' ? 'warning' : 'success'](
					r.reason === 'incomplete'
						? 'Finish the project setup first.'
						: 'Everything is already up to date.'
				);
		} finally {
			launching = false;
		}
	}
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
	const previewBbox = $derived(
		(previewData?.bbox as [number, number, number, number] | null) ?? null
	);
	const previewLoading = $derived(regionPreview.isFetching);

	// Map-data freshness → build-status word + dot (single enum→words point for the map
	// card; the running case is handled by `mapBuilding` in the card derivation below).
	const dataBadge = $derived.by(() => {
		switch (analysis?.map_layers.status) {
			case 'current':
				return { label: 'Ready', dot: 'bg-emerald-500' };
			case 'stale':
			case 'incomplete':
				return { label: 'Needs rebuild', dot: 'bg-amber-500' };
			case 'failed':
				return { label: 'Build failed', dot: 'bg-destructive' };
			default:
				return { label: 'Not built', dot: 'bg-muted-foreground' };
		}
	});
	// Indicators freshness → build-status word + dot (enum→words point for that card).
	const indicatorBadge = $derived.by(() => {
		switch (analysis?.indicators.status) {
			case 'current':
				return { label: 'Ready', dot: 'bg-emerald-500' };
			case 'stale':
			case 'incomplete':
				return { label: 'Needs rebuild', dot: 'bg-amber-500' };
			case 'failed':
				return { label: 'Compute failed', dot: 'bg-destructive' };
			default:
				return { label: 'Not computed', dot: 'bg-muted-foreground' };
		}
	});
	const dataSubtitle = $derived(
		m?.has_data
			? `${m.layers.length} map layer${m.layers.length === 1 ? '' : 's'}`
			: 'No layers built yet'
	);
	const metaChips = $derived<ProjectHomeMetaChip[]>([
		{ label: regionLabel, icon: MapPin },
		...(countryCode ? [{ label: countryCode, icon: Globe2, mono: true }] : []),
		{ label: String(cfg.target_year), icon: CalendarDays, mono: true }
	]);

	// No region yet — the shared first-step both cards show (region gates the whole
	// pipeline).
	const REGION_REQUIRED = {
		status: 'Region required',
		statusDot: 'bg-amber-500',
		detail: 'Define a region first',
		progress: null,
		action: { mode: 'link', label: 'Define region', href: '/settings/region' } as const
	};
	// Neutral loading state — never offer a `start` button before analysis resolves.
	const CHECKING = {
		status: 'Checking…',
		statusDot: 'bg-muted-foreground',
		detail: 'Checking project status…',
		progress: null,
		action: { mode: 'hint', label: '' } as const
	};
	// Config can't be applied yet (region set but required fields missing → backend
	// reports `incomplete` for BOTH stages together). A `start` button here would only
	// no-op + toast, so point to the missing setting instead.
	const SETUP_INCOMPLETE = $derived({
		status: 'Setup incomplete',
		statusDot: 'bg-amber-500',
		detail: 'Finish project setup first',
		progress: null,
		action: {
			mode: 'link',
			label: 'Finish setup',
			href: readiness.firstMissingHref ?? '/settings/general'
		} as const
	});

	// Two cards, one grammar (dot+word, count subtitle, running-only bar, one action).
	// Exactly one `start` button shows at a time: the actionable "frontier" of the
	// sequential pipeline (region → map → indicators → results).
	const mapStatus = $derived.by(() => {
		if (!hasRegion) return REGION_REQUIRED;
		if (!analysis) return CHECKING;
		if (mapBuilding)
			return {
				status: 'Building…',
				statusDot: 'bg-amber-500',
				detail: runProg.total ? `${runProg.count} of ${runProg.total} steps` : 'In progress…',
				progress: runProg.total ? runProg.pct : null,
				action: { mode: 'link', label: 'View progress', href: '/explore' } as const
			};
		if (mapCurrent)
			return {
				status: 'Ready',
				statusDot: 'bg-emerald-500',
				detail: dataSubtitle,
				progress: null,
				action: { mode: 'link', label: 'View map', href: '/explore' } as const
			};
		if (analysis.map_layers.status === 'incomplete') return SETUP_INCOMPLETE;
		// missing | stale | failed → the frontier: start (or retry) a build.
		const s = analysis.map_layers.status;
		return {
			status: dataBadge.label,
			statusDot: dataBadge.dot,
			detail:
				s === 'missing'
					? 'No layers built yet'
					: s === 'failed'
						? 'Last build failed'
						: 'Rebuild to refresh',
			progress: null,
			action: {
				mode: 'start',
				label: s === 'missing' ? 'Build map layers' : 'Rebuild map layers'
			} as const
		};
	});
	const indicatorStatus = $derived.by(() => {
		if (!hasRegion) return REGION_REQUIRED;
		if (!analysis) return CHECKING;
		if (!mapCurrent && !indComputing)
			return {
				status: 'Waiting for map layers',
				statusDot: 'bg-muted-foreground',
				detail: 'Build map layers first',
				progress: null,
				action: { mode: 'hint', label: 'Build map layers first' } as const
			};
		if (indComputing)
			return {
				status: 'Computing…',
				statusDot: 'bg-amber-500',
				detail: runProg.total ? `${runProg.count} of ${runProg.total} computed` : 'In progress…',
				progress: runProg.total ? runProg.pct : null,
				action: { mode: 'link', label: 'View progress', href: '/indicators' } as const
			};
		if (analysis.indicators.status === 'current')
			return {
				status: 'Ready',
				statusDot: 'bg-emerald-500',
				detail: total ? `${computed} of ${total} computed` : 'Computed',
				progress: null,
				action: {
					mode: 'link',
					label: 'View results',
					href: resultsReady ? '/results' : '/indicators'
				} as const
			};
		// map ready, indicators missing | stale | failed → the frontier: start (or retry).
		// (`incomplete` is unreachable here — it only occurs when map is incomplete too,
		// caught by the "Waiting for map layers" branch above.)
		const s = analysis.indicators.status;
		return {
			status: indicatorBadge.label,
			statusDot: indicatorBadge.dot,
			detail:
				s === 'missing'
					? 'Compute to see results'
					: s === 'failed'
						? 'Last compute failed'
						: 'Recompute to refresh',
			progress: null,
			action: {
				mode: 'start',
				label: s === 'missing' ? 'Compute indicators' : 'Recompute indicators'
			} as const
		};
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

	// The single "open the example" operation every entry point funnels to (hero CTA,
	// welcome dialog via ?example). Load the projects list FIRST (ensureQueryData →
	// cached-or-fetch) so we resolve the server-seeded row instead of minting a
	// duplicate — codename is UNIQUE, so a fresh uuid would become
	// `las-palmas-example_2`. A miss (dev with seeding off) correctly mints it.
	async function openExample() {
		selectorError = null;
		const list = await queryClient.ensureQueryData({
			queryKey: queryKeys.projects(),
			queryFn: fetchProjects
		});
		const row = list.find((p) => p.codename === LAS_PALMAS_CODENAME);
		const existing = row
			? { id: row.project_id, name: row.name, codename: row.codename }
			: undefined;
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

		<ProjectStatusCards {mapStatus} {indicatorStatus} onstart={advance} />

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
