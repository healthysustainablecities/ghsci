<script lang="ts">
	import { analysisStateQuery } from '$lib/api/analysis';
	import { catalogEnumsQuery, regionPreviewQuery, type RegionInput } from '$lib/api/queries';
	import { layersManifestQuery } from '$lib/api/layers';
	import { projectIndicatorsQuery } from '$lib/api/indicators';
	import { isWorkflowTerminal, projectWorkflowStateQuery, startWorkflow } from '$lib/api/workflow';
	import { queryKeys } from '$lib/api/queryKeys';
	import { activePhase, phaseLabel, progressPct } from '$lib/workflow/phase';
	import { problemMessage } from '$lib/api/submit';
	import { useQueryClient } from '@tanstack/svelte-query';
	import { toast } from 'svelte-sonner';
	import ProjectHomeHeader, {
		type ProjectHomeMetaChip
	} from '$lib/components/project/home/ProjectHomeHeader.svelte';
	import ProjectReadinessBanner from '$lib/components/project/home/ProjectReadinessBanner.svelte';
	import ProjectRegionPreview from '$lib/components/project/home/ProjectRegionPreview.svelte';
	import ProjectStatusCards from '$lib/components/project/home/ProjectStatusCards.svelte';
	import GettingStartedChecklist from '$lib/components/onboarding/GettingStartedChecklist.svelte';
	import { computeSignals } from '$lib/onboarding/signals';
	import { InlineMessage } from '$lib/components/ui/inline-message';
	import { getProjectReadiness } from '$lib/settings/readiness';
	import { projectStore } from '$lib/stores/project.svelte';
	import { topbar } from '$lib/stores/topbar.svelte';
	import { goto } from '$app/navigation';
	import { projectPath, settingsHref } from '$lib/nav/paths';
	import { CalendarDays, Globe2, MapPin } from '@lucide/svelte';

	// Warm the catalog-enums cache so the config forms load instantly later (the
	// section nav + API/preferences chrome now live in the app top bar).
	catalogEnumsQuery();

	// No top-bar action on the dashboard — clear any left by the previous route.
	$effect(() => {
		topbar.clear();
	});

	// --- Project overview status (shown when a project is open) ------------------
	const projectId = () => projectStore.id;
	const manifest = layersManifestQuery(projectId);
	const listing = projectIndicatorsQuery(projectId);
	const analysisState = analysisStateQuery(projectId);
	const projectWorkflow = projectWorkflowStateQuery(projectId);
	const qc = useQueryClient();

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

	const activeWorkflow = $derived(
		projectWorkflow.data && !isWorkflowTerminal(projectWorkflow.data.status)
			? projectWorkflow.data
			: null
	);
	const executingPhase = $derived(activePhase(activeWorkflow?.phases ?? []));
	const running = $derived(
		analysis?.overall_status === 'running' || activeWorkflow !== null
	);
	// Human-readable detail for the currently executing workflow phase.
	const runDetail = $derived(
		phaseLabel(executingPhase?.phase_key) ||
			(analysis?.map_layers.status === 'running' ? 'Building input layers' : '')
	);
	const workflowProgress = $derived(
		executingPhase && executingPhase.tasks_total
			? {
					count: executingPhase.tasks_succeeded ?? 0,
					total: executingPhase.tasks_total,
					pct: progressPct(executingPhase.tasks_succeeded ?? 0, executingPhase.tasks_total)
				}
			: null
	);

	// Start or resume the server-owned workflow. The server determines the first
	// required phase; `launching` prevents duplicate requests before polling observes
	// the newly created workflow.
	let launching = $state(false);
	async function advance() {
		if (launching) return;
		launching = true;
		try {
			const { data, error } = await startWorkflow(projectStore.id);
			if (error || !data) {
				toast.error(problemMessage(error, 'Could not start the analysis.'));
				return;
			}
			if (!data.workflow_run_id) toast.success('Everything is already up to date.');
			// Scoped: only what a workflow start can change. Unkeyed, this
			// refetched every mounted query — layer GeoJSON included — for a
			// POST that touched one workflow row.
			for (const key of [
				queryKeys.analysisState(projectStore.id),
				queryKeys.projectWorkflowState(projectStore.id),
				queryKeys.layers(projectStore.id),
				queryKeys.projectIndicators(projectStore.id)
			]) {
				void qc.invalidateQueries({ queryKey: key });
			}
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

	// No region yet — region gates the whole pipeline.
	const REGION_REQUIRED = {
		status: 'Region required',
		statusDot: 'bg-amber-500',
		detail: 'Define a region first',
		progress: null,
		action: {
			mode: 'link',
			label: 'Define region',
			href: settingsHref(projectStore.id, 'region')
		} as const
	};
	// Neutral loading state — never offer a `start` button before analysis resolves.
	const CHECKING = {
		status: 'Checking…',
		statusDot: 'bg-muted-foreground',
		detail: 'Checking project status…',
		progress: null,
		action: { mode: 'hint', label: '' } as const
	};
	// Config can't be applied yet (region set but required fields missing). A `start`
	// button here would only no-op + toast, so point to the missing setting instead.
	const SETUP_INCOMPLETE = $derived({
		status: 'Setup incomplete',
		statusDot: 'bg-amber-500',
		detail: 'Finish project setup first',
		progress: null,
		action: {
			mode: 'link',
			label: 'Finish setup',
			href: readiness.firstMissingHref ?? settingsHref(projectStore.id, 'general')
		} as const
	});

	// ONE card, one grammar (dot + word, detail line, running-only bar, one action).
	//
	// This used to be two cards — "Map layers" and "Indicators" — each with its own
	// status, its own progress and its own button ("Build map layers" /
	// "Compute indicators"), plus a third state where the second card sat disabled
	// reading "Waiting for map layers". That published GHSCI's internal two-run
	// pipeline as the user's mental model, and it contradicted the single Run
	// analysis command everywhere else. `overall_status` already folds both phases
	// with the right precedence (running > failed > incomplete > stale > missing),
	// so the whole ~120-line frontier calculation collapses to this table. The phase
	// appears in exactly one place: the detail line while a run is in flight.
	const analysisStatus = $derived.by(() => {
		if (!hasRegion) return REGION_REQUIRED;
		if (!analysis) return CHECKING;
		if (running)
			return {
				status: 'Running…',
				statusDot: 'bg-amber-500',
				detail: workflowProgress
					? `${runDetail} · ${workflowProgress.count} of ${workflowProgress.total}`
					: runDetail || 'In progress…',
				// No merged percentage: the two phases count different things (terminal
				// tasks vs computed indicators), so a single bar spanning both would be
				// a fiction. The bar describes the phase named beside it.
				progress: workflowProgress?.pct ?? null,
				action: {
					mode: 'link',
					label: 'View progress',
					href: projectPath(projectStore.id, 'analysis')
				} as const
			};
		switch (analysis.overall_status) {
			case 'incomplete':
				return SETUP_INCOMPLETE;
			case 'current':
				return {
					status: 'Ready',
					statusDot: 'bg-emerald-500',
					detail: total ? `${computed} of ${total} indicators · ${dataSubtitle}` : dataSubtitle,
					progress: null,
					action: {
						mode: 'link',
						label: 'View analysis',
						href: projectPath(projectStore.id, 'analysis')
					} as const
				};
			case 'stale':
				return {
					status: 'Out of date',
					statusDot: 'bg-amber-500',
					detail: 'Settings changed since the last run',
					progress: null,
					action: { mode: 'start', label: 'Update analysis' } as const
				};
			case 'failed':
				return {
					status: 'Failed',
					statusDot: 'bg-destructive',
					detail: 'The last run did not finish',
					progress: null,
					action: { mode: 'start', label: 'Run again' } as const
				};
			default:
				return {
					status: 'Not run yet',
					statusDot: 'bg-muted-foreground',
					detail: 'Run the analysis to build layers and compute indicators',
					progress: null,
					action: { mode: 'start', label: 'Run analysis' } as const
				};
		}
	});
</script>

<svelte:head><title>GHSCI — Dashboard</title></svelte:head>

<main class="mx-auto max-w-5xl space-y-6 px-6 py-10">
	<div class="space-y-5">
		<ProjectHomeHeader
			name={cfg.name}
			description={cfg.description}
			meta={metaChips}
			settingsHref={readiness.complete
				? settingsHref(projectStore.id, 'general')
				: readiness.firstMissingHref}
			onswitch={() => goto('/?projects')}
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
				actionHref={settingsHref(projectStore.id, 'region')}
				actionLabel="Define region"
			/>
		{:else}
			<ProjectReadinessBanner {readiness} />
		{/if}
	</div>

	<ProjectStatusCards {analysisStatus} onstart={advance} />

	<GettingStartedChecklist signals={onboardingSignals} />
</main>
