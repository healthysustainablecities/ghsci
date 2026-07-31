<script lang="ts">
	import { page } from '$app/state';
	import { goto, replaceState } from '$app/navigation';
	import { deleteProjectAndReconcile } from '$lib/api/projectActions';
	import { queryKeys } from '$lib/api/queryKeys';
	import { analysisStateQuery, resultsExist } from '$lib/api/analysis';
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
	// Results are reachable whenever they EXIST — same predicate the nav gate and
	// the Results route use, so the dashboard link can't disagree. Currency is a
	// property of the results, not a precondition for reaching them.
	const resultsReady = $derived(resultsExist(indicatorItems, analysis));

	// Live run progress — the SAME binding the top-bar badge uses, so the card count
	// can never disagree with the badge. Only one run is ever in flight (sequential
	// orchestrator), so `runProg` reflects whichever phase is under way.
	const runProg = activeRunProgress(() => indicatorItems);
	// Running if EITHER activeRun is tracking a run (which carries the live count) OR
	// the polled analysis state says so. The analysis signal is authoritative on a
	// fresh load: activeRun re-attaches async (/runs/in-flight), so without it the
	// card would briefly flash a Run button mid-run. When only analysis knows,
	// runProg has no counts yet → "In progress…" with no bar until they arrive.
	const running = $derived(runProg.running || analysis?.overall_status === 'running');
	// The ONE place the internal phase names survive: a detail line describing what
	// the run is doing right now. Never a command, a card, a destination or a status.
	const phaseLabel = $derived(
		runProg.kind === 'indicator_only' || runProg.kind === 'report_only'
			? 'Computing indicators'
			: analysis?.map_layers.status === 'running' || runProg.kind
				? 'Building input layers'
				: ''
	);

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
			href: readiness.firstMissingHref ?? '/settings/general'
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
				detail: runProg.total
					? `${phaseLabel} · ${runProg.count} of ${runProg.total}`
					: (phaseLabel ?? 'In progress…'),
				// No merged percentage: the two phases count different things (terminal
				// tasks vs computed indicators), so a single bar spanning both would be
				// a fiction. The bar describes the phase named beside it.
				progress: runProg.total ? runProg.pct : null,
				action: { mode: 'link', label: 'View progress', href: '/analysis' } as const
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
						href: resultsReady ? '/analysis' : '/indicators'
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
		try {
			await deleteProjectAndReconcile(id, name, queryClient);
		} catch (e) {
			deleteError = e instanceof Error ? e.message : String(e);
		}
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

		<ProjectStatusCards {analysisStatus} onstart={advance} />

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
