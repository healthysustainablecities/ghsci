<script lang="ts">
	import { ArrowRight, TriangleAlert } from '@lucide/svelte';
	import { MediaQuery } from 'svelte/reactivity';
	import { accessViewQuery, walkingMap } from '#lib/api/access.js';
	import type { AddressLookupResponse } from '#lib/api/addressLookup.js';
	import { analysisStateQuery } from '#lib/api/analysis.js';
	import { creditHtml, projectAttributionQuery } from '#lib/api/attribution.js';
	import { citySummaryQuery } from '#lib/api/citySummary.js';
	import { cityResultVersion, projectIndicatorsQuery } from '#lib/api/indicators.js';
	import { lastFailure } from '#lib/api/lastFailure.svelte.js';
	import { isHeldByRun } from '#lib/api/queryClient.js';
	import { projectWorkspaceQuery, resultVersion } from '#lib/api/workspace.js';
	import { layerGeojsonQuery, layersManifestQuery } from '#lib/api/layers.js';
	import { projectMetricsQuery, savedDisplay } from '#lib/api/metrics.js';
	import { catalogEnumsQuery, regionPreviewQuery } from '#lib/api/queries.js';
	import { isWorkflowTerminal, projectWorkflowStateQuery } from '#lib/api/workflow.js';
	import { BUFFER_PROP } from '#lib/components/map/aoi.js';
	import { featureCollectionBounds } from '#lib/components/map/bounds.js';
	import AboutFigures from '#lib/components/project/home/AboutFigures.svelte';
	import AddressLookup from '#lib/components/project/home/AddressLookup.svelte';
	import CityProfile from '#lib/components/project/home/CityProfile.svelte';
	import { cityFacts } from '#lib/components/project/home/citySummary.js';
	import { factTexts, visibleFigures } from '#lib/components/project/home/profile.js';
	import ProfileMap from '#lib/components/project/home/ProfileMap.svelte';
	import type { MapRaster } from '#lib/components/project/home/profileMap.js';
	import ProjectOverviewHero from '#lib/components/project/home/ProjectOverviewHero.svelte';
	import ProjectPlaceCard from '#lib/components/project/home/ProjectPlaceCard.svelte';
	import ProjectStateBlock, {
		type SetupStep,
		type StageSummary
	} from '#lib/components/project/home/ProjectStateBlock.svelte';
	import { definitions, topicViews, type TopicInput } from '#lib/components/project/home/topics.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import { projectPath, settingsHref } from '#lib/nav/paths.js';
	import { projectSectionHref } from '#lib/nav/sections.js';
	import { ONBOARDING_STEPS, stepDone, stepHref } from '#lib/onboarding/manifest.js';
	import { regionKindLabel, regionPreviewable } from '#lib/region/previewable.js';
	import { getProjectReadiness } from '#lib/settings/readiness.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import { currentRun } from '#lib/workflow/currentRun.svelte.js';
	import { missingResults } from '#lib/workflow/runStatus.js';
	import { activePhase, progressPct } from '#lib/workflow/phase.js';
	import { cn, formatNumber } from '#lib/utils.js';
	import * as m from '#lib/paraglide/messages.js';
	import {
		freshnessLabel,
		phaseActivity,
		projectStatus,
		reasonText,
		runCommandLabel,
		statusCondition,
		type Condition
	} from '#lib/workflow/vocabulary.js';

	// With results, current or out of date, the Overview is the city's profile. In
	// every other state it is the project card: the project's single current condition,
	// the single next action, and the two outputs at a glance. It carries no progress
	// bar: the run's status owns progress and counts a different denominator per
	// phase, so a second bar here could only disagree with it.
	//
	// It holds no run CONTROL, and this page sends no request that starts work (the
	// address lookup only reads). But two of its branches now ISSUE the command, by
	// linking to `analysis?autorun=1`: a CTA reading "Run analysis" that lands the user on a
	// page where they must find a second, much smaller button also reading "Run
	// analysis" asks for one decision twice. Analysis consumes that intent exactly
	// once and remains the only executor.
	//
	// The other five branches stay pure navigation, deliberately. `current` would
	// auto-fire a forced full re-run — a job of many minutes — over results the user
	// came to read. `failed` needs the diagnosis read before choosing retry versus
	// rebuild, and the restart phase is picked from state this page never consults.
	// `running` has no run to start. `!stateKnown` must not name a command it cannot
	// yet know is the right one.
	const projectId = () => projectStore.id;

	// Warm shared settings options so setup pages open immediately.
	catalogEnumsQuery();

	const analysisState = analysisStateQuery(projectId);
	const projectWorkflow = projectWorkflowStateQuery(projectId);
	const manifest = layersManifestQuery(projectId);
	const listing = projectIndicatorsQuery(projectId);

	const analysis = $derived(analysisState.data);
	const analysisFailure = lastFailure(analysisState);
	const activeWorkflow = $derived(
		projectWorkflow.data && !isWorkflowTerminal(projectWorkflow.data.status)
			? projectWorkflow.data
			: null
	);
	const executingPhase = $derived(activePhase(activeWorkflow?.phases ?? []));
	const running = $derived(analysis?.overall_status === 'running' || activeWorkflow !== null);

	// --- results during a run ---------------------------------------------------
	// A run keeps the project's database from readers while the data is prepared, and on
	// DuckDB while the indicators are computed too; the reports are written beside
	// readers. While it is kept, the listing (fetched once, never polled) reports nothing
	// computed, and the reads of the results answer 409.
	// Results that exist are then WITHHELD, not absent. So the page keeps the last
	// generation it saw listed, or holds the results' place if it saw none, and asks
	// again each time a phase ends: that is when the database may be readable.
	let releasedAt = $state(0);
	// The listing on hand was read before the last phase ended.
	const relisting = $derived(Math.max(listing.dataUpdatedAt, listing.errorUpdatedAt) < releasedAt);
	const unsettled = $derived(running || relisting);

	// The city's figures, once whole-city results are published. Keyed by their
	// result sets, so a new generation fetches fresh figures.
	const listedVersion = $derived(cityResultVersion(listing.data));
	// The page is mounted anew for each project, so this is always the open one's.
	let lastListed = $state<string | null>(null);
	$effect(() => {
		if (listedVersion) lastListed = listedVersion;
	});
	const cityVersion = $derived(listedVersion ?? (unsettled ? lastListed : null));
	const citySummary = citySummaryQuery(projectId, () => cityVersion);
	const catalog = projectMetricsQuery(() => ({
		projectId: projectId(),
		savedDisplay: savedDisplay(projectStore.lastSavedJson),
		enabled: cityVersion !== null
	}));
	const listingFailure = lastFailure(listing);
	const citySummaryFailure = lastFailure(citySummary);
	const catalogFailure = lastFailure(catalog);
	// The published report, offered beside the city's figures.
	const workspace = projectWorkspaceQuery(projectId);
	// No figure before the project's display choices are known: a hidden one must not show.
	const cityFigures = $derived(
		catalog.data ? visibleFigures(catalog.data.items, citySummary.data?.figures ?? []) : []
	);
	const cityLine = $derived(factTexts(cityFigures));
	const cfg = $derived(projectStore.config);
	// Anything to say before the figures: why they are out of date, or a run.
	const bannered = $derived(running || analysis?.overall_status !== 'current');

	/** What the last run could not make, though it finished: no other word on the page
	 *  would say that a chapter is absent for that reason. */
	const missing = $derived.by(() => {
		if (running || analysis?.overall_status === 'failed') return null;
		const found = missingResults(currentRun.current?.phases ?? []);
		if (!found?.count) return null;
		const { what } = found;
		return what === 'heat'
			? m.overview_missing_heat()
			: what === 'green'
				? m.overview_missing_green()
				: m.overview_missing_some();
	});

	// The topics and the generation they state. The last ones stay while the next
	// generation is read, so a run's end does not take the page from under its reader.
	const readTopics = $derived.by(() => {
		if (!catalog.data || !citySummary.data) return null;
		const input: TopicInput = {
			metrics: catalog.data.items,
			figures: citySummary.data.figures,
			heatWindow: citySummary.data.heat_window ?? null,
			config: cfg,
			outdated: bannered
		};
		const topics = topicViews(input);
		return {
			version: cityVersion,
			computedAt: citySummary.data.computed_at,
			facts: cityLine,
			topics,
			sentences: definitions(input, topics)
		};
	});
	let lastTopics = $state.raw<typeof readTopics>(null);
	$effect(() => {
		if (readTopics) lastTopics = readTopics;
	});
	const below = $derived(readTopics ?? lastTopics);
	const hasProfile = $derived(
		cityLine.length > 0 ||
			!!readTopics?.topics.some(({ measures }) => measures.some(({ text }) => text !== null))
	);
	// What the project card states about the city itself.
	const facts = $derived(cityFacts(catalog.data?.items ?? [], citySummary.data?.figures ?? []));

	const readiness = $derived(getProjectReadiness(cfg));
	// `firstMissingHref` is RELATIVE by contract (readiness.ts) — every registry in
	// this app holds relative slugs and the consumer scopes them. Three call sites
	// here used it raw, so "Continue setup" resolved to /projects/settings/region.
	const continueHref = $derived(projectPath(projectStore.id, readiness.firstMissingHref));
	const analysisHref = $derived(projectSectionHref(projectStore.id, 'analysis'));
	// The two branches whose CTA is a genuine run verb carry the command with them.
	const runHref = $derived(`${analysisHref}?autorun=1`);

	const preparing = $derived(running && executingPhase?.phase_key === 'data_preparation');
	// Until the indicators are done, the results that can be read are the last run's; in
	// the report phase they are already this one's.
	const previousResults = $derived(
		hasProfile &&
			['data_preparation', 'indicator_computation'].includes(executingPhase?.phase_key ?? '')
	);
	// A run reports its results as running, a first one too; then only the date of those
	// it replaces says that there are any.
	const hasResults = $derived(
		!!analysis &&
			(analysis.results.status === 'running'
				? analysis.results.completed_at != null
				: analysis.results.status !== 'missing')
	);
	const withheld = $derived(
		hasResults &&
			!hasProfile &&
			!catalogFailure.current &&
			(relisting ||
				(running && (listedVersion === null || isHeldByRun(citySummaryFailure.current))))
	);
	let lastPhase: string | undefined;
	// The top bar has the data read again. Before the page updates, so it never shows the end of a phase with the old listing.
	$effect.pre(() => {
		const phase = executingPhase?.phase_key;
		if (lastPhase && phase !== lastPhase) releasedAt = Date.now();
		lastPhase = phase;
	});

	// --- identity -------------------------------------------------------------

	// This page used to carry a third, STRICTER copy of the predicate (a `place`
	// also needed osm_type + osm_id), so a region that previews fine on
	// Settings→Region and on Analysis rendered nothing here. `regionPreviewable`
	// is the shared lax one — the question is "can we draw it", not "can we run".
	const dashboardRegion = $derived(regionPreviewable(cfg.region) ? cfg.region : null);
	const hasRegion = $derived(dashboardRegion != null);
	const regionPreview = regionPreviewQuery(() => dashboardRegion);
	const previewData = $derived(regionPreview.data);
	const previewLoading = $derived(regionPreview.isFetching);
	const regionGeometry = $derived(
		(previewData?.geometry_geojson as GeoJSON.Geometry | null | undefined) ?? null
	);
	const bufferGeometry = $derived(
		(previewData?.buffer_geojson as GeoJSON.Geometry | null | undefined) ?? null
	);

	// The response's `bbox` bounds the REGION only, so framing to it clipped the
	// buffer halo — the study area is the region AND its catchment buffer, and half
	// of it ran off the top of the hero. Union of what is actually drawn.
	const heroBbox = $derived(
		featureCollectionBounds({
			type: 'FeatureCollection',
			features: [regionGeometry, bufferGeometry]
				.filter((g): g is GeoJSON.Geometry => g != null)
				.map((geometry) => ({ type: 'Feature' as const, geometry, properties: {} }))
		}) ??
			(previewData?.bbox as [number, number, number, number] | null) ??
			null
	);

	const meta = $derived([
		cfg.region.query || regionKindLabel(cfg.region.kind),
		...(cfg.country?.code || cfg.region.country_code
			? [(cfg.country?.code || cfg.region.country_code) as string]
			: []),
		String(cfg.target_year),
		// Until the city's facts exist, the study area's size rides the region
		// preview this page already fetches. The boundary's own area, not
		// `area_sqkm`, which is the buffered footprint the data is downloaded over.
		...(previewData?.boundary_area_sqkm != null && !facts.length
			? [`${formatNumber(previewData.boundary_area_sqkm, { maximumFractionDigits: 1 })} km²`]
			: [])
	]);

	// --- the city profile -----------------------------------------------------
	// Shown for results that can be read, whatever the last run did to them: a stopped
	// run leaves the earlier ones in place. An unfinished configuration needs the project
	// card, and a project with no results yet never gets an empty profile.
	const profiled = $derived(
		readiness.complete &&
			!!analysis &&
			hasResults &&
			(running || ['current', 'stale', 'failed'].includes(analysis.overall_status))
	);
	const profilePending = $derived(
		profiled &&
			!hasProfile &&
			(withheld ||
				(listing.isPending && !listingFailure.current) ||
				(cityVersion !== null &&
					((citySummary.isPending && !citySummaryFailure.current) ||
						(catalog.isPending && !catalogFailure.current))))
	);
	const showProfile = $derived(profiled && (hasProfile || profilePending));
	/** The city's profile or the project card: neither, until it is known which. */
	const undecided = $derived(
		readiness.complete && analysisState.isPending && !analysisFailure.current
	);
	// The area the results were computed over. The settings' own can have changed
	// since, which is one way results go out of date; it stands in when the published
	// one cannot be read.
	const publishedRegion = layerGeojsonQuery(
		projectId,
		() => 'region',
		() =>
			showProfile &&
			!preparing &&
			!!manifest.data?.layers.some((layer) => layer.type_slug === 'region'),
		() => manifest.data?.version ?? null
	);
	const studyArea = $derived(
		publishedRegion.data?.features.find((feature) => !feature.properties?.[BUFFER_PROP])
			?.geometry ?? regionGeometry
	);
	const regionPending = $derived(
		manifest.isPending || publishedRegion.isLoading || (!studyArea && previewLoading)
	);
	// The map keeps the last one while the next generation's is read, as the topics do.
	let lastArea = $state.raw<typeof studyArea>(null);
	$effect(() => {
		if (!regionPending && studyArea) lastArea = studyArea;
	});
	const mapArea = $derived(regionPending ? lastArea : studyArea);
	const attribution = projectAttributionQuery(
		projectId,
		() => (showProfile && manifest.data?.version) || null
	);
	const credits = $derived(
		(attribution.data?.credits ?? []).map((credit) =>
			creditHtml(credit, {
				licence: m.map_credit_licence(),
				licenceNotStated: m.map_credit_licence_not_stated()
			})
		)
	);
	// Tailwind's `md` and `lg`: from the first on the card is over the map, not under it.
	const wide = new MediaQuery('min-width: 48rem', true);
	const large = new MediaQuery('min-width: 64rem', true);
	// Where the address looked up is, and its walks.
	let pin = $state<{ lon: number; lat: number } | null>(null);
	let walks = $state.raw<AddressLookupResponse['rows'] | null>(null);

	// --- the topics, and the measure on the map ---------------------------------

	/** Nothing to show yet: the places are held. */
	const holding = $derived(profilePending && !below);

	let chosen = $state<string | null>(null);
	/** The measure on the map: the reader's, else the first there is a figure of. */
	const measure = $derived.by(() => {
		const all = below?.topics.flatMap(({ measures }) => measures) ?? [];
		return (
			all.find(({ slug }) => slug === chosen) ?? all.find(({ text }) => text !== null) ?? all[0]
		);
	});
	const source = $derived(measure?.map?.source ?? null);
	const accessView = accessViewQuery(
		projectId,
		() => (source && 'access' in source ? source.access : null),
		() => (showProfile ? (below?.version ?? null) : null)
	);
	const accessFailure = lastFailure(accessView);
	// The grid results and their rasters, with the generation of city results they were published
	// beside. Kept like the figures: a run can empty the workspace while it lasts.
	type GridRaster = { url: string | null; resultSetId: string };
	let gridRasters = $state.raw<{ version: string; items: Map<string, GridRaster> } | null>(null);
	$effect(() => {
		const version = resultVersion(workspace.data?.city_indicators.items ?? []);
		if (version)
			gridRasters = {
				version,
				items: new Map(
					(workspace.data?.map_indicators.items ?? []).map((item) => [
						item.slug,
						{ url: item.raster_url ?? null, resultSetId: item.result_set_id }
					])
				)
			};
	});
	// The input layers' rasters, held through a run: it replaces them before the figures.
	let layerRasters = $state.raw<Map<string, string | null> | null>(null);
	$effect(() => {
		if (!unsettled && manifest.data)
			layerRasters = new Map(
				manifest.data.layers.map((layer) => [layer.id, layer.raster_url ?? null])
			);
	});
	/** The raster of the measure on the map, only ever of the figures' own generation. */
	const raster = $derived.by((): MapRaster => {
		const known = (url: string | null, state: MapRaster['state'] = 'ready'): MapRaster => ({
			url,
			none: null,
			walk: null,
			tally: null,
			resultSetId: null,
			state
		});
		if (!source) return known(null);
		if ('access' in source)
			return walkingMap(projectStore.id, accessView, accessFailure.current, unsettled);
		if ('layer' in source) {
			if (!layerRasters) return known(null, unsettled ? 'busy' : 'pending');
			return known(layerRasters.get(source.layer) ?? null);
		}
		if (gridRasters && gridRasters.version === below?.version)
			return { ...known(null), ...gridRasters.items.get(source.grid) };
		const awaited = relisting || (!running && workspace.isFetching);
		return known(null, awaited ? 'pending' : running ? 'busy' : 'ready');
	});

	// --- setup steps (branch a) ----------------------------------------------

	const setupSteps = $derived.by<SetupStep[]>(() => {
		const nextId = ONBOARDING_STEPS.find((step) => !stepDone(readiness, step.id))?.id;
		return ONBOARDING_STEPS.map((step) => ({
			id: step.id,
			label: step.label(),
			desc: step.desc(),
			href: projectPath(projectStore.id, stepHref(readiness, step.id)),
			done: stepDone(readiness, step.id),
			next: step.id === nextId
		}));
	});

	// --- the two outputs, at a glance ----------------------------------------

	const layerCount = $derived(manifest.data?.has_data ? (manifest.data.layers.length ?? 0) : 0);
	const computedCount = $derived(listing.data?.indicators_computed ?? 0);

	// `undefined` is "not answered yet", distinct from any verdict the server can
	// send. Without this the page states "Not run" / "Ready to run" during the first
	// paint — and for as long as the API is unreachable — which is a confident claim
	// about work that may well exist.
	const stateKnown = $derived(analysis !== undefined);

	const stages = $derived.by<StageSummary[]>(() => {
		// A phase that is executing right now reports the run; a settled one reports
		// whether its output is usable. Same rule the run's status applies.
		const dataStatus =
			executingPhase?.phase_key === 'data_preparation' ? 'running' : analysis?.map_layers.status;
		const indicatorStatus =
			executingPhase?.phase_key === 'indicator_computation'
				? 'running'
				: analysis?.indicators.status;
		return [
			{
				label: 'Prepared data',
				status: freshnessLabel(dataStatus) || 'Not run',
				detail: layerCount ? `${layerCount} map layer${layerCount === 1 ? '' : 's'}` : '',
				href: projectSectionHref(projectStore.id, 'data'),
				condition: statusCondition(dataStatus)
			},
			{
				label: 'Indicators',
				status: freshnessLabel(indicatorStatus) || 'Not run',
				// Gated on what has been COMPUTED, not on how big the catalog is —
				// "Not run · 0 of 55" put a denominator on work that hasn't started, while
				// Prepared data next to it said only "Not run". A count appears once there
				// is one, exactly as `layerCount` does above.
				detail: computedCount ? `${computedCount} of ${listing.data?.indicators_total}` : '',
				href: analysisHref,
				condition: statusCondition(indicatorStatus)
			}
		];
	});

	// --- the one state machine ------------------------------------------------

	type OverviewState = {
		condition: Condition;
		conditionLabel: string;
		action: { label: string; href?: string; onclick?: () => void };
		title: string;
		detail?: string;
		note?: string;
		reasons?: string[];
		steps?: SetupStep[];
		/** Up to date: the pill says so, and the card lists what the project holds
		 *  in place of the state block. */
		links?: { label: string; href: string }[];
	};

	const overview = $derived.by<OverviewState>(() => {
		if (!readiness.complete) {
			return {
				condition: 'none',
				conditionLabel: 'Not set up',
				action: {
					label: hasRegion ? 'Continue setup' : 'Define the study area',
					href: hasRegion ? continueHref : settingsHref(projectStore.id, 'region')
				},
				title: 'Set up the project',
				detail: 'These sections are required before the analysis can run.',
				note: `${readiness.completedRequiredCount} of ${readiness.requiredCount} required sections complete`,
				steps: setupSteps
			};
		}

		if (!stateKnown) {
			return {
				condition: 'none',
				conditionLabel: '',
				action: { label: 'Open analysis', href: analysisHref },
				title: 'Checking the project…',
				detail: 'Reading the state of the prepared data and the indicator results.'
			};
		}

		const { condition, label: conditionLabel } = projectStatus(analysis?.overall_status, !!missing);

		if (running) {
			const done = executingPhase?.steps_done ?? 0;
			const total = executingPhase?.steps_total ?? 0;
			return {
				condition: 'busy',
				conditionLabel: 'Running',
				action: { label: 'Follow progress', href: analysisHref },
				title: phaseActivity(executingPhase?.phase_key) || 'Running the workflow',
				detail: withheld
					? m.profile_results_withheld()
					: previousResults
						? m.profile_previous_results()
						: 'The workflow continues in the background, whether or not this page is open.',
				// A tally, not a bar. The run's status owns progress and counts a
				// different denominator per phase; a second bar here could only
				// disagree with it.
				note: total ? `${m.run_step({ done, total })} · ${progressPct(done, total)}%` : ''
			};
		}

		if (analysis?.overall_status === 'current') {
			return {
				condition,
				conditionLabel,
				action: { label: 'Explore results', href: analysisHref },
				title: 'Results are up to date',
				// No state block: "Up to date" is the pill, and the counts are these links.
				links: [
					...(layerCount
						? [
								{
									label: `${layerCount} map layer${layerCount === 1 ? '' : 's'}`,
									href: projectSectionHref(projectStore.id, 'data')
								}
							]
						: []),
					...(computedCount
						? [
								{
									label: `${computedCount} indicator${computedCount === 1 ? '' : 's'}`,
									href: analysisHref
								}
							]
						: [])
				]
			};
		}

		if (analysis?.overall_status === 'stale' || analysis?.overall_status === 'incomplete') {
			return {
				condition,
				conditionLabel,
				action: { label: runCommandLabel(analysis?.overall_status), href: runHref },
				title: 'Results are out of date',
				// The reason list below IS the detail, and the CTA already says where to go.
				reasons: (analysis.reasons.length ? analysis.reasons : analysis.results.reason_codes).map(
					reasonText
				)
			};
		}

		if (analysis?.overall_status === 'failed' && projectWorkflow.data?.status === 'cancelled') {
			return {
				condition: 'none',
				conditionLabel: m.status_cancelled(),
				action: { label: m.run_command_update(), href: runHref },
				title: m.run_bar_cancelled(),
				detail: currentRun.current?.seen ?? ''
			};
		}

		if (analysis?.overall_status === 'failed') {
			return {
				condition,
				conditionLabel,
				action: { label: m.overview_see_failure(), onclick: currentRun.open },
				title: m.run_bar_stopped(),
				detail: [currentRun.current?.seen, m.overview_failed_detail()].filter(Boolean).join(' ')
			};
		}

		return {
			condition,
			conditionLabel,
			action: { label: runCommandLabel(analysis?.overall_status), href: runHref },
			title: 'Ready to run'
		};
	});
</script>

{#snippet stateBlock()}
	<ProjectStateBlock
		title={overview.title}
		detail={overview.detail ?? ''}
		note={overview.note ?? ''}
		reasons={overview.reasons ?? []}
		steps={overview.steps ?? []}
		stages={readiness.complete && stateKnown ? stages : []}
	/>
{/snippet}

<svelte:head><title>{cfg.name || 'Project'} — GHSCI</title></svelte:head>

{#if undecided}
	<LoadingState message={m.project_opening()} />
{:else if showProfile}
	<div class="flex h-full flex-col">
		{#if bannered}
			<div class="px-4 pt-4 lg:px-6">
				<div
					class="bg-card text-card-foreground flex flex-wrap items-center justify-between gap-x-6 gap-y-3 rounded-xl border px-4 py-3"
				>
					<ProjectStateBlock
						title={overview.title}
						detail={overview.detail ?? ''}
						note={overview.note ?? ''}
						reasons={overview.reasons ?? []}
					/>
					<Button
						href={overview.action.href}
						onclick={overview.action.onclick}
						data-role="next-action"
						size="sm"
					>
						{overview.action.label}
						<ArrowRight aria-hidden="true" />
					</Button>
				</div>
			</div>
		{/if}
		{#if missing}
			<p class="flex flex-wrap items-center gap-x-2 px-4 py-2 text-sm lg:px-6">
				<TriangleAlert class="text-attention-foreground size-4 shrink-0" aria-hidden="true" />
				{missing}
				<button
					type="button"
					class="touch-area underline underline-offset-2"
					onclick={currentRun.open}
				>
					{m.overview_see_failure()}
				</button>
			</p>
		{/if}
		<!-- One screen: the map, and the card over it; on a phone the card under it. -->
		<div
			class={cn(
				'relative grid flex-1 grid-rows-[minmax(18rem,1fr)_auto] md:block md:min-h-120',
				bannered && !missing && 'mt-4',
				(bannered || missing) && 'border-t'
			)}
		>
			<div class="relative overflow-hidden md:absolute md:inset-0">
				{#if holding || (regionPending && !mapArea)}
					<!-- The ground of the map's own curtain, so that one becomes the other. -->
					<div class="bg-card absolute inset-0"></div>
				{:else if mapArea}
					<!-- Room under the city for the closed legend: up to 125 px on a touch screen. -->
					<ProfileMap
						projectId={projectStore.id}
						name={cfg.name}
						region={mapArea}
						measure={measure?.map ?? null}
						measureName={measure?.name}
						{raster}
						{pin}
						{credits}
						wide={wide.current}
						padding={wide.current
							? { top: 64, left: 64, right: large.current ? 440 : 376, bottom: 140 }
							: { top: 64, left: 16, right: 56, bottom: 136 }}
					/>
					<AddressLookup projectId={projectStore.id} city={cfg.name} bind:pin bind:walks />
				{:else}
					<p class="text-muted-foreground p-4 text-sm">
						{unsettled ? m.profile_map_busy() : m.profile_map_missing()}
					</p>
				{/if}
			</div>
			<CityProfile
				name={cfg.name}
				facts={below?.facts ?? []}
				topics={below?.topics ?? []}
				bind:selected={() => measure?.slug ?? null, (slug) => (chosen = slug)}
				{walks}
				pending={holding}
				reports={workspace.data?.reports}
				{analysisHref}
				nextAction={!bannered}
			>
				{#snippet about()}
					<AboutFigures
						projectId={projectStore.id}
						facts={below?.facts ?? []}
						sentences={below?.sentences ?? []}
						computedAt={below?.computedAt}
						dataHref={projectSectionHref(projectStore.id, 'data')}
						generation={manifest.data?.version ?? null}
					/>
				{/snippet}
			</CityProfile>
		</div>
	</div>
{:else}
	<ProjectOverviewHero
		{hasRegion}
		{regionGeometry}
		{bufferGeometry}
		bbox={heroBbox}
		loading={previewLoading}
	>
		<ProjectPlaceCard
			name={cfg.name}
			{meta}
			description={cfg.description ?? ''}
			condition={overview.condition}
			conditionLabel={overview.conditionLabel}
			action={overview.action}
			editHref={settingsHref(projectStore.id, 'region')}
			{facts}
			links={overview.links ?? []}
			children={overview.links ? undefined : stateBlock}
			compareId={hasProfile ? projectStore.id : null}
			reports={workspace.data?.reports}
		/>
	</ProjectOverviewHero>
{/if}
