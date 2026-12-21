<script lang="ts">
	import { useQueryClient } from '@tanstack/svelte-query';
	import { ArrowRight } from '@lucide/svelte';
	import { untrack } from 'svelte';
	import { MediaQuery } from 'svelte/reactivity';
	import { accessViewQuery, walkingMap } from '#lib/api/access.js';
	import { analysisStateQuery } from '#lib/api/analysis.js';
	import { citySummaryQuery } from '#lib/api/citySummary.js';
	import { projectIndicatorsQuery } from '#lib/api/indicators.js';
	import { queryKeys } from '#lib/api/queryKeys.js';
	import { statusOf } from '#lib/api/submit.js';
	import { projectWorkspaceQuery } from '#lib/api/workspace.js';
	import { layerGeojsonQuery, layersManifestQuery } from '#lib/api/layers.js';
	import { projectMetricsQuery, savedDisplay } from '#lib/api/metrics.js';
	import { catalogEnumsQuery, regionPreviewQuery } from '#lib/api/queries.js';
	import { isWorkflowTerminal, projectWorkflowStateQuery } from '#lib/api/workflow.js';
	import { BUFFER_PROP } from '#lib/components/map/aoi.js';
	import { featureCollectionBounds } from '#lib/components/map/bounds.js';
	import AddressLookup from '#lib/components/project/home/AddressLookup.svelte';
	import CityProfile from '#lib/components/project/home/CityProfile.svelte';
	import { cityFacts } from '#lib/components/project/home/citySummary.js';
	import MinuteLegend from '#lib/components/project/home/MinuteLegend.svelte';
	import {
		factRows,
		cardSide,
		headlineRows,
		METRES_PER_MINUTE,
		MINUTE_BREAKS,
		MINUTE_RAMP,
		visibleFigures
	} from '#lib/components/project/home/profile.js';
	import ProfileMap from '#lib/components/project/home/ProfileMap.svelte';
	import ProfileTopic, { type GridRaster } from '#lib/components/project/home/ProfileTopic.svelte';
	import ProfileSources from '#lib/components/project/home/ProfileSources.svelte';
	import ProjectOverviewHero from '#lib/components/project/home/ProjectOverviewHero.svelte';
	import ProjectPlaceCard from '#lib/components/project/home/ProjectPlaceCard.svelte';
	import ProjectStateBlock, {
		type SetupStep,
		type StageSummary
	} from '#lib/components/project/home/ProjectStateBlock.svelte';
	import { topicViews, type TopicMap } from '#lib/components/project/home/topics.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Skeleton } from '#lib/components/ui/skeleton/index.js';
	import { projectPath, settingsHref } from '#lib/nav/paths.js';
	import { projectSectionHref } from '#lib/nav/sections.js';
	import { ONBOARDING_STEPS, stepDone, stepHref } from '#lib/onboarding/manifest.js';
	import { regionPreviewable } from '#lib/region/previewable.js';
	import { getProjectReadiness } from '#lib/settings/readiness.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import { activePhase, progressPct } from '#lib/workflow/phase.js';
	import { formatDate, formatNumber } from '#lib/utils.js';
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
	// bar: the run chip owns progress and counts a different denominator per
	// phase, so a second bar here could only disagree with it.
	//
	// It holds no run CONTROL — Analysis still owns every one, and this page sends
	// no request that starts work (the address lookup only reads). But two of its branches now ISSUE the command, by linking to
	// `analysis?autorun=1`: a CTA reading "Run analysis" that lands the user on a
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
	const versionOf = (cityResults: readonly { result_set_id?: string | null }[]) =>
		cityResults.map((item) => item.result_set_id).join(',') || null;
	const listedVersion = $derived(
		versionOf(
			(listing.data?.items ?? []).filter((item) => item.computed && item.result_grain === 'region')
		)
	);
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
	// The published report, offered beside the city's figures.
	const workspace = projectWorkspaceQuery(projectId);
	// No figure before the project's display choices are known: a hidden one must not show.
	const cityFigures = $derived(
		catalog.data ? visibleFigures(catalog.data.items, citySummary.data?.figures ?? []) : []
	);
	const hasProfile = $derived(
		headlineRows(cityFigures).length > 0 || factRows(cityFigures).length > 0
	);
	// What the project card states about the city itself.
	const facts = $derived(cityFacts(catalog.data?.items ?? [], citySummary.data?.figures ?? []));

	const cfg = $derived(projectStore.config);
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
			!catalog.isError &&
			(relisting || (running && (listedVersion === null || statusOf(citySummary.error) === 409)))
	);
	const queryClient = useQueryClient();
	let lastPhase: string | undefined;
	// Before the page updates, so it never shows the end of a phase with the old listing.
	$effect.pre(() => {
		const phase = executingPhase?.phase_key;
		if (lastPhase && phase !== lastPhase) {
			const id = projectStore.id;
			releasedAt = Date.now();
			for (const queryKey of [
				queryKeys.projectIndicators(id),
				queryKeys.citySummaries(id),
				queryKeys.accessViews(id),
				queryKeys.projectAttributions(id),
				queryKeys.projectWorkspace(id),
				queryKeys.layerGeojson(
					id,
					'region',
					untrack(() => manifest.data?.version ?? null)
				)
			])
				void queryClient.invalidateQueries({ queryKey });
		}
		lastPhase = phase;
	});

	// --- identity -------------------------------------------------------------

	function regionKindLabel(kind: string): string {
		return (
			{
				bounds: 'Bounding box',
				place: 'Place',
				file: 'Boundary file',
				wkt: 'WKT geometry',
				geojson: 'GeoJSON'
			}[kind] ?? kind
		);
	}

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
	// Shown for results that are current or out of date, and through a re-run over
	// them; a failed run or an unfinished configuration needs the project card. A
	// project with no results yet never gets an empty one.
	const profiled = $derived(
		readiness.complete &&
			!!analysis &&
			hasResults &&
			(running || ['current', 'stale'].includes(analysis.overall_status))
	);
	const profilePending = $derived(
		profiled &&
			!hasProfile &&
			(withheld ||
				listing.isPending ||
				(cityVersion !== null && (citySummary.isPending || catalog.isPending)))
	);
	const showProfile = $derived(profiled && (hasProfile || profilePending));
	// Anything to say before the figures: why they are out of date, or a run.
	const bannered = $derived(running || analysis?.overall_status !== 'current');

	const dailyNeeds = accessViewQuery(
		projectId,
		() => 'daily_needs',
		() => (showProfile ? cityVersion : null)
	);
	const heroMap = $derived(walkingMap(projectStore.id, dailyNeeds, unsettled));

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
	const mapPending = $derived(profilePending || heroMap.state === 'pending' || regionPending);
	// Tailwind `lg`, where the legend sits over the map.
	/** The room the address card takes from the map: its widest, and its margins. */
	const ADDRESS_CARD_PX = 384;
	const wide = new MediaQuery('min-width: 64rem', true);
	// Where the address looked up is.
	let pin = $state<{ lon: number; lat: number } | null>(null);

	// --- the topics -----------------------------------------------------------

	// The topics and the generation they state. The last ones stay while the next
	// generation is read, so a run's end does not take the page from under its reader.
	const readTopics = $derived(
		catalog.data && citySummary.data
			? {
					version: cityVersion,
					computedAt: citySummary.data.computed_at,
					topics: topicViews({
						metrics: catalog.data.items,
						figures: citySummary.data.figures,
						heatWindow: citySummary.data.heat_window ?? null,
						config: cfg,
						outdated: bannered
					})
				}
			: null
	);
	let lastTopics = $state.raw<typeof readTopics>(null);
	$effect(() => {
		if (readTopics) lastTopics = readTopics;
	});
	const below = $derived(readTopics ?? lastTopics);
	// The grid results' rasters, with the generation of city results they were published
	// beside. Kept like the figures: a run can empty the workspace while it lasts.
	let gridRasters = $state.raw<{ version: string; urls: Map<string, string | null> } | null>(null);
	$effect(() => {
		const version = versionOf(workspace.data?.city_indicators.items ?? []);
		if (version)
			gridRasters = {
				version,
				urls: new Map(
					(workspace.data?.map_indicators.items ?? []).map((item) => [
						item.slug,
						item.raster_url ?? null
					])
				)
			};
	});
	/** The raster of a map of a grid result, only ever of the figures' own generation. */
	function gridRasterOf(map: TopicMap | null): GridRaster | undefined {
		if (!map || !('grid' in map.source)) return undefined;
		if (gridRasters && gridRasters.version === below?.version)
			return { url: gridRasters.urls.get(map.source.grid) ?? null, state: 'ready' };
		const awaited = relisting || (!running && workspace.isFetching);
		return { url: null, state: awaited ? 'pending' : running ? 'busy' : 'ready' };
	}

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
		// whether its output is usable. Same rule the run chip applies.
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
		action: { label: string; href: string };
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

		const { condition, label: conditionLabel } = projectStatus(analysis?.overall_status);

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
				// A tally, not a bar. The run chip owns progress and counts a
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

		if (analysis?.overall_status === 'failed') {
			return {
				condition,
				conditionLabel,
				// Deep-links straight into the inspector rather than dropping the user
				// on the workspace to go looking for the failure.
				action: { label: 'Inspect the failure', href: `${analysisHref}?panel=workflow` },
				title: 'The last run stopped',
				detail: 'Analysis shows the task that stopped and can resume from it.'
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

{#if showProfile}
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
				<Button href={overview.action.href} data-role="next-action" size="sm">
					{overview.action.label}
					<ArrowRight aria-hidden="true" />
				</Button>
			</div>
		</div>
	{/if}
	<!-- The profile comes first in the page, so a phone shows it above the map. -->
	<div
		class="bg-card text-card-foreground grid border-b lg:min-h-[45rem] xl:min-h-[41rem] lg:grid-cols-[1.25fr_1fr]"
		class:mt-4={bannered}
		class:border-t={bannered}
	>
		<CityProfile
			projectId={projectStore.id}
			name={cfg.name}
			figures={cityFigures}
			computedAt={citySummary.data?.computed_at}
			pending={profilePending}
			reports={workspace.data?.reports}
			dataHref={projectSectionHref(projectStore.id, 'data')}
			{analysisHref}
			nextAction={!bannered}
		/>
		<div class="relative min-w-0 lg:order-first">
			{#if mapPending}
				<Skeleton class="h-[60vh] rounded-none lg:h-full" />
			{:else}
				<ProfileMap
					region={studyArea}
					valueRaster={heroMap.url}
					noResultRaster={heroMap.none}
					breaks={MINUTE_BREAKS.map((minute) => minute * METRES_PER_MINUTE)}
					ramp={MINUTE_RAMP}
					alt={m.profile_map_alt({ name: cfg.name })}
					missing={heroMap.state === 'busy' ? m.profile_map_busy() : undefined}
					{pin}
					padding={wide.current
						? { top: 72, left: 32, right: 32, bottom: 160 }
						: { top: 72, left: 24, right: 24, bottom: 24 }}
					pinPadding={wide.current
						? {
								top: 72,
								bottom: 160,
								left: 32,
								right: 32,
								[cardSide(studyArea, pin)]: ADDRESS_CARD_PX
							}
						: undefined}
					class="min-h-[60vh] lg:min-h-0"
				>
					{#snippet legend()}
						<div
							class="bg-card text-card-foreground px-5 py-3 lg:absolute lg:right-4 lg:bottom-9 lg:w-max lg:max-w-[calc(100%-2rem)] lg:rounded-xl lg:border lg:px-3 lg:py-2.5 lg:shadow-sm"
						>
							<MinuteLegend
								title={m.profile_map_title()}
								subtitle={m.profile_map_subtitle()}
								horizon={heroMap.horizon}
							/>
						</div>
					{/snippet}
					{#snippet overlay()}
						<AddressLookup
							projectId={projectStore.id}
							city={cfg.name}
							region={studyArea}
							bind:pin
						/>
					{/snippet}
				</ProfileMap>
			{/if}
		</div>
	</div>
	{#if below}
		<div class="bg-card text-card-foreground">
			{#each below.topics as topic, index (topic.id)}
				<ProfileTopic
					projectId={projectStore.id}
					name={cfg.name}
					{topic}
					version={below.version}
					region={studyArea}
					{regionPending}
					{unsettled}
					gridRaster={gridRasterOf(topic.map)}
					{analysisHref}
					flip={index % 2 === 1}
				/>
			{/each}
		</div>
		<footer
			class="bg-card text-muted-foreground grid gap-6 px-5 py-7 text-xs lg:grid-cols-2 lg:gap-11 lg:px-14"
		>
			<div>
				<h2 class="text-foreground mb-1.5 text-sm font-semibold">{m.profile_footer_about()}</h2>
				{#if below.computedAt}
					<p>{m.profile_footer_run({ date: formatDate(below.computedAt) })}</p>
				{/if}
				<p>{m.profile_footer_same_run()}</p>
			</div>
			<ProfileSources projectId={projectStore.id} generation={manifest.data?.version ?? null} />
		</footer>
	{/if}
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
			project={hasProfile ? { projectId: projectStore.id, name: cfg.name } : null}
			reports={workspace.data?.reports}
		/>
	</ProjectOverviewHero>
{/if}
