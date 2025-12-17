<script lang="ts">
	import { page } from '$app/stores';
	import {
		Button,
		Column,
		Grid,
		InlineNotification,
		Row
	} from 'carbon-components-svelte';
	import { onMount } from 'svelte';
// Components
import {
	BulkProgressHeader,
	JobProgressGallery,
	createLatestPerIndicatorFilter
} from '$lib/components/indicator-runner';
import IndicatorList from '$lib/components/indicators/IndicatorList.svelte';
// Stores
	import {
		cleanupJobMonitoring,
		getJobs,
		initializeJobMonitoring,
		refreshJobs,
		runBulkIndicators
	} from '$lib/components/indicator-runner';
	import { indicatorsStore } from '$lib/stores/indicators.svelte';

import type { IndicatorSchema } from '$lib/components/indicators';
import { appState } from '$lib/state/app';
import type { components } from '$lib/types/api';
import { get } from 'svelte/store';

	// Reactive state with Svelte 5 runes
	let bulkJobIds = $state<string[]>([]);
	let loading = $state(false);
	let error = $state<string | null>(null);
let refreshing = $state(false);

	// Store uses Svelte 5 runes, so direct reactivity works automatically

	// Reactive computations
	let jobsList = $derived(getJobs());
	let hasActiveJobs = $derived(jobsList.some(job =>
		job.status === 'running' || job.status === 'queued'
	));
	let selectedIndicatorIds = $derived(indicatorsStore.getSelectedIds());
	let availableIndicators = $derived(() => {
		const state = indicatorsStore.state;
		return Object.values(state)
			.map((registry) => registry.schema)
			.filter((schema): schema is IndicatorSchema => schema !== null);
	});

let selectedIndicators = $derived(
		selectedIndicatorIds.map(id => indicatorsStore.getSchema(id)).filter(Boolean)
	);


	// Settings from appState
let currentSettings = $derived.by(() => {
		const state = get(appState);
		const config = state.settings?.config || {};

		return {
			region: config.region,
			network: config.network || { type: 'service', service_url: 'osmnx' },
			population: config.population || { type: 'service', service_url: 'ghspop' },
			osm: config.osm,
			pois: config.pois,
			raster: config.raster,
		};
});

const galleryFilterFn = createLatestPerIndicatorFilter();

	// Initialize bulk job IDs from URL parameters
	$effect(() => {
		const url = $page.url;
		const bulkParam = url.searchParams.get('bulk');

		if (bulkParam) {
			bulkJobIds = bulkParam.split(',').filter(Boolean);
		} else {
			bulkJobIds = [];
		}
	});

	// Initialize job monitoring on component mount only (non-reactive)
	// Use onMount instead of $effect to prevent tracking reactive dependencies
	onMount(() => {
		initializeJobMonitoring();

		// Cleanup when component unmounts
		return () => {
			cleanupJobMonitoring();
		};
	});

	// Handler functions
	async function handleBulkRun() {
		console.log('handleBulkRun called');
		const selectedIds = indicatorsStore.getSelectedIds();
		console.log('selectedIds count:', selectedIds.length, 'hasActiveJobs:', hasActiveJobs);

		if (selectedIds.length === 0 || hasActiveJobs) {
			console.log('Early return - no indicators selected or active jobs exist');
			return;
		}

		console.log('Starting bulk run...');
		loading = true;
		error = null;

		try {
			console.log('About to call runBulkIndicators with', selectedIds.length, 'indicators');

			// For now, use simple bulk execution without custom parameters
			// TODO: Re-enable parameter mapping once basic functionality works
			bulkJobIds = await runBulkIndicators(selectedIds, currentSettings);

			console.log('Bulk execution completed, job count:', bulkJobIds.length);

			// Removed URL navigation - jobs will appear in the job history automatically

		} catch (err) {
			console.error('Bulk run failed:', err);
			error = err instanceof Error ? err.message : 'Failed to start bulk execution';
		} finally {
			loading = false;
		}
	}


	async function handleRefreshJobs() {
		refreshing = true;
		try {
			await refreshJobs();
		} catch (err) {
			console.error('Failed to refresh jobs:', err);
		} finally {
			refreshing = false;
		}
	}

	// Legacy handler for backward compatibility
	function handleIndicatorSelect(indicator: IndicatorSchema) {
		console.log('indicator selected:', indicator);
		// Could add single indicator selection logic here
	}

	type JobResponse = components['schemas']['JobResponse'];

	function handleJobSelect(job: JobResponse) {
		console.log('job selected:', job);
	}
</script>

<svelte:head>
	<title>Indicator Results & Task Management - GHSci</title>
	<meta name="description" content="Run indicators and monitor task execution" />
</svelte:head>

<div class="results-page">
<Grid>
	<Row>
		<Column>
			<div class="section-card">
				<div class="section-header">
					<div>
						<h2>Indicators</h2>
					</div>

					<Button
						kind="primary"
						size="small"
						on:click={handleBulkRun}
						disabled={hasActiveJobs || loading || selectedIndicatorIds.length === 0}
						aria-label="Run {selectedIndicatorIds.length} selected indicators"
						title={`Disabled: ${hasActiveJobs
							? 'Active jobs running'
							: loading
								? 'Starting...'
								: selectedIndicatorIds.length === 0
									? 'No indicators selected'
									: 'Ready'}`}
					>
						Run Selected ({selectedIndicatorIds.length})
					</Button>
				</div>

				<IndicatorList />
			</div>
		</Column>
	</Row>
	<Row>
		<Column>
			<div class="section-card">
				<div class="section-header">
					<div>
						<h2>Summary</h2>
					</div>

					<div class="job-stats">
						<span class="active">
							{jobsList.filter((j) => j.status === 'running').length} running
						</span>

						<Button
							kind="ghost"
							size="small"
							on:click={handleRefreshJobs}
							aria-label="Refresh job list"
							disabled={refreshing}
						>
							{refreshing ? 'Refreshing…' : 'Refresh'}
						</Button>
					</div>
				</div>

				{#if error}
					<InlineNotification kind="error" title="Execution Error" subtitle={error} hideCloseButton />
				{/if}

				{#if bulkJobIds.length > 0}
					<BulkProgressHeader jobIds={bulkJobIds} />
				{/if}
			</div>
		</Column>
	</Row>

	<Row>
		<Column>
			<div class="section-card">
				<div class="section-header">
					<div>
						<h2>Tasks</h2>
					</div>
				</div>
				<JobProgressGallery autoMonitor={false} filterFn={galleryFilterFn} onSelect={handleJobSelect} />
			</div>
		</Column>
	</Row>

</Grid>
</div>

<style>
	.results-page {
		min-height: calc(100vh - 2rem);
		display: flex;
		flex-direction: column;
		padding: 2rem 0 3rem;
		color: var(--cds-text-primary);
	}

	.results-page :global(.cds--grid) {
		row-gap: 2rem;
	}

	.results-page :global(.cds--row) {
		width: min(1200px, 100%);
		margin: 0 auto;
	}

	.section-card {
        color: white;
		padding: 1.75rem;
		display: flex;
		flex-direction: column;
		gap: 1.25rem;


	}

	.section-header {
		display: flex;
		justify-content: space-between;
		align-items: center;
		padding-bottom: 0.85rem;
		border-bottom: 1px solid color-mix(in srgb, var(--cds-border-subtle) 60%, transparent);
		gap: 1rem;
	}

	.section-header h2 {
		margin: 0;
		font-size: 1.35rem;
		font-weight: 600;
		color: var(--cds-text-primary);
	}

	.job-stats {
		display: flex;
		align-items: center;
		gap: 1rem;
		font-size: 0.9rem;
		color: var(--cds-text-secondary);
		white-space: nowrap;
	}

	.job-stats .active {
		color: var(--cds-support-success);
		font-weight: 600;
	}
</style>
