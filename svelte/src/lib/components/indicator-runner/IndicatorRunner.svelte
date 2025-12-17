<script lang="ts">
	import { appState } from '$lib/state/app';
	import { Button, InlineNotification, Loading } from 'carbon-components-svelte';
	import { Play } from 'carbon-icons-svelte';
	import JobProgressMonitor from './components/JobProgressMonitor.svelte';
	import LayerPreview from './components/LayerPreview.svelte';
	import {
		cancelJob,
		cleanupJobMonitoring,
		clearError,
		initializeJobMonitoring,
		jobStreamStatus,
		runJob,
		useActiveJobState,
		useBulkRunningState,
		useHasActiveJobsState,
		useIsLoadingState,
		useJobErrorState,
		useJobsState
	} from './stores/job-execution.store.svelte';
	import type { IndicatorRunnerProps } from './types/local.types';
	import { formatDate, jobStatusUtils } from './utils/job-status.utils';

	// Props using Svelte 5 runes
	let { indicator, parameters, onJobComplete, compact = false }: IndicatorRunnerProps = $props();

	// Component state
	let activeTab = $state(0);
	let selectedJobId = $state<string | null>(null);
	let currentSettings = $state<Record<string, unknown>>({
		region: undefined,
		network: { type: 'service', service_url: 'osmnx' },
		population: { type: 'service', service_url: 'ghspop' }
	});

	// Reactive computations using Svelte 5 runes
let jobList = $derived(useJobsState());
let currentActiveJob = $derived(useActiveJobState());
let hasRunningJobs = $derived(useHasActiveJobsState());
let loading = $derived(useIsLoadingState());
let executionError = $derived(useJobErrorState());
let bulkRunning = $derived(useBulkRunningState());
let streamStatus = $derived(jobStreamStatus);
let canRunJob = $derived(!hasRunningJobs && !bulkRunning);
let selectedJob = $derived.by(() => {
	if (!selectedJobId) return null;
	return jobList.find((job) => job.id === selectedJobId) ?? null;
});
const streamStatusBanners = {
	connecting: {
		kind: 'info' as const,
		title: 'Connecting to live updates',
		subtitle: 'Listening for indicator progress events...'
	},
	error: {
		kind: 'warning' as const,
		title: 'Live updates temporarily unavailable',
		subtitle: 'Still retrying automatically. You can refresh jobs manually if needed.'
	}
};
let streamBanner = $derived(streamStatusBanners[streamStatus] ?? null);
let highlightedJobId = $derived(selectedJobId ?? currentActiveJob?.id ?? null);

	// Initialize job monitoring on component mount
	$effect(() => {
		initializeJobMonitoring();

		// Cleanup when component unmounts
		return () => {
			cleanupJobMonitoring();
		};
	});

	// Keep project settings reactive
	$effect(() => {
		const unsubscribe = appState.subscribe((state) => {
			const config = state.settings?.config || {};
			currentSettings = {
				region: config.region,
				network: config.network || { type: 'service', service_url: 'osmnx' },
				population: config.population || { type: 'service', service_url: 'ghspop' },
				osm: config.osm,
				pois: config.pois,
				raster: config.raster
			};
		});

		return () => {
			unsubscribe();
		};
	});

	// Handle job execution
	async function handleRunJob() {
		try {
			await runJob({
				indicatorId: indicator.id,
				parameters,
				settings: currentSettings
			});

			// Switch to monitor tab when job starts
			activeTab = 1;
		} catch (err) {
			console.error('Failed to run job:', err);
			// Error is handled by the store and displayed in UI
		}
	}

	// Handle job selection
	function handleJobSelect(jobId: string | null) {
		selectedJobId = jobId;
	onJobSelect?.(jobId);
	}

	// Handle job completion
	function handleJobComplete(job: any) {
		onJobComplete?.(job);
	}

	// Handle job cancellation
	async function handleJobCancel(jobId: string) {
		try {
			await cancelJob(jobId);
		} catch (err) {
			console.error('Failed to cancel job:', err);
		}
	}

	// Handle viewing results
	function handleViewResults(jobId: string) {
		// This would navigate to results viewer or open results modal
		console.log('View results for job:', jobId);
	}

</script>

<div class="indicator-runner {compact ? 'compact' : ''}">
	<!-- Header (conditional size based on compact mode) -->
	{#if !compact}
		<div class="indicator-runner-header">
			<div class="indicator-info">
				<h3 class="indicator-title">{indicator.name}</h3>
				<p class="indicator-description">{indicator.description}</p>
				{#if indicator.version}
					<span class="indicator-version">v{indicator.version}</span>
				{/if}
			</div>
		</div>
	{:else}
		<div class="indicator-runner-header compact">
			<div class="indicator-info">
				<h4 class="indicator-title">{indicator.name}</h4>
				{#if indicator.version}
					<span class="indicator-version">v{indicator.version}</span>
				{/if}
			</div>
		</div>
	{/if}

	<!-- Error Display -->
	{#if executionError}
		<InlineNotification
			kind="error"
			title="Execution Error"
			subtitle={executionError}
			on:close={() => clearError()}
		/>
	{/if}

	{#if streamBanner}
		<InlineNotification
			kind={streamBanner.kind}
			title={streamBanner.title}
			subtitle={streamBanner.subtitle}
			hideCloseButton
		/>
	{/if}

	<!-- Main Content (conditional based on compact mode) -->
	{#if !compact}
		<!-- Navigation Buttons -->
		<div class="navigation-tabs">
			<Button
				kind={activeTab === 0 ? 'primary' : 'secondary'}
				size="sm"
				onclick={() => (activeTab = 0)}
			>
				Configure & Run
			</Button>
			<Button
				kind={activeTab === 1 ? 'primary' : 'secondary'}
				size="sm"
				onclick={() => (activeTab = 1)}
				disabled={!hasRunningJobs && !currentActiveJob}
			>
				Monitor Progress
			</Button>
		</div>

		<!-- Tab Content -->
		{#if activeTab === 0}
			<!-- Configure & Run Tab -->
			<div class="run-tab-content">
				<!-- Layer Preview -->
				<LayerPreview {indicator} settings={currentSettings} />

				<!-- Parameters Display (if any) -->
				{#if parameters && Object.keys(parameters).length > 0}
					<div class="parameters-section">
						<h4>Parameters</h4>
						<div class="parameters-grid">
							{#each Object.entries(parameters) as [key, value]}
								<div class="parameter-item">
									<strong>{key}:</strong>
									<span>{String(value)}</span>
								</div>
							{/each}
						</div>
					</div>
				{/if}

				<!-- Run Button -->
				<div class="run-section">
					<Button
						onclick={handleRunJob}
						disabled={!canRunJob || loading}
						size="lg"
						class="run-button"
						aria-label={loading
							? 'Starting indicator execution'
							: 'Run indicator computation'}
					>
						{#if loading}
							<Loading size={16} />
							Starting...
						{:else}
							<Play size={16} />
							Run Indicator
						{/if}
					</Button>

					{#if hasRunningJobs}
						<p class="run-disabled-message">
							Another job is currently running. Wait for it to complete or cancel it first.
						</p>
					{:else if bulkRunning}
						<p class="run-disabled-message">
							A bulk operation is currently running. Wait for it to complete before starting new
							jobs.
						</p>
					{/if}
				</div>
			</div>
		{:else if activeTab === 1}
			<!-- Monitor Progress Tab -->
			<div class="monitor-layout">
				<aside class="job-history-panel" aria-label="Job history">
					<div class="job-history-header">
						<h4>Job History</h4>
						{#if highlightedJobId}
							<button class="clear-selection" type="button" onclick={() => handleJobSelect(null)}>
								Clear
							</button>
						{/if}
					</div>

					{#if jobList.length === 0}
						<p class="empty-history">No jobs have been run yet.</p>
					{:else}
						<ul class="job-history-list">
							{#each jobList as job (job.id)}
								<li>
									<button
										type="button"
										class={`job-history-item ${highlightedJobId === job.id ? 'active' : ''}`}
										onclick={() => handleJobSelect(job.id)}
										aria-pressed={highlightedJobId === job.id}
									>
										<div class="job-history-item__title">
											<span class="job-indicator">{job.indicator_id}</span>
											<span class={`job-status-tag status-${job.status}`}>
												{jobStatusUtils.getStatusLabel(job.status)}
											</span>
										</div>
										<small class="job-history-item__timestamp">
											{formatDate(job.createdAt || null)}
										</small>
									</button>
								</li>
							{/each}
						</ul>
					{/if}
				</aside>

				<div class="monitor-content">
					{#if currentActiveJob}
						<JobProgressMonitor
							job={currentActiveJob}
							onComplete={handleJobComplete}
							onCancel={handleJobCancel}
							onViewResults={handleViewResults}
						/>
					{:else if selectedJobId}
						{#if selectedJob}
							<JobProgressMonitor
								job={selectedJob}
								onComplete={handleJobComplete}
								onCancel={handleJobCancel}
								onViewResults={handleViewResults}
							/>
						{:else}
							<InlineNotification
								kind="info"
								title="Job Not Found"
								subtitle="The selected job could not be found."
								hideCloseButton
							/>
						{/if}
					{:else}
						<div class="no-job-selected">
							<p>Select a job from the history to monitor its progress.</p>
						</div>
					{/if}
				</div>
			</div>
		{/if}
	{:else}
		<!-- Compact mode: Direct job monitor -->
		{#if currentActiveJob}
			<JobProgressMonitor
				job={currentActiveJob}
				onComplete={handleJobComplete}
				onCancel={handleJobCancel}
				onViewResults={handleViewResults}
			/>
		{:else}
			<div class="compact-placeholder">
				<p>Job starting...</p>
			</div>
		{/if}
	{/if}
</div>

<style>
	.indicator-runner {
		width: 100%;
		max-width: 1200px;
		margin: 0 auto;
	}

	.indicator-runner.compact {
		max-width: none;
		margin: 0;
	}

	.indicator-runner-header.compact {
		margin-bottom: 1rem;
		padding-bottom: 0.75rem;
	}

	.indicator-runner-header.compact .indicator-title {
		font-size: 1.125rem;
		margin: 0;
	}

	.compact-placeholder {
		display: flex;
		justify-content: center;
		align-items: center;
		padding: 2rem;
		color: var(--cds-text-secondary);
	}

	.navigation-tabs {
		display: flex;
		gap: 0.5rem;
		margin-bottom: 1.5rem;
		padding-bottom: 1rem;
		border-bottom: 1px solid var(--cds-border-subtle);
	}

	.indicator-runner-header {
		display: flex;
		justify-content: space-between;
		align-items: flex-start;
		margin-bottom: 2rem;
		padding-bottom: 1.5rem;
		border-bottom: 1px solid var(--cds-border-subtle);
	}

	.indicator-info {
		flex: 1;
		min-width: 0;
	}

	.indicator-title {
		margin: 0 0 0.5rem 0;
		font-size: 1.5rem;
		font-weight: 600;
		color: var(--cds-text-primary);
	}

	.indicator-description {
		margin: 0 0 0.75rem 0;
		color: var(--cds-text-secondary);
		line-height: 1.5;
	}

	.indicator-version {
		display: inline-block;
		padding: 0.125rem 0.5rem;
		background-color: var(--cds-background-accent);
		color: var(--cds-text-primary);
		font-size: 0.75rem;
		font-weight: 500;
		border-radius: 0.25rem;
	}

	.run-tab-content {
		display: flex;
		flex-direction: column;
		gap: 2rem;
	}

	.parameters-section {
		margin-top: 1rem;
	}

	.parameters-section h4 {
		margin: 0 0 1rem 0;
		font-size: 1.125rem;
		font-weight: 600;
		color: var(--cds-text-primary);
	}

	.parameters-grid {
		display: grid;
		grid-template-columns: repeat(auto-fit, minmax(250px, 1fr));
		gap: 0.75rem;
	}

	.parameter-item {
		display: flex;
		justify-content: space-between;
		align-items: center;
		padding: 0.75rem;
		background-color: var(--cds-layer);
		border: 1px solid var(--cds-border-subtle);
		border-radius: 0.375rem;
	}

	.parameter-item strong {
		color: var(--cds-text-primary);
	}

	.parameter-item span {
		color: var(--cds-text-secondary);
		font-family: monospace;
	}

	.run-section {
		display: flex;
		flex-direction: column;
		align-items: center;
		gap: 1rem;
		padding: 2rem;
		background-color: var(--cds-layer);
		border: 1px solid var(--cds-border-subtle);
		border-radius: 0.5rem;
	}

	.run-disabled-message {
		margin: 0;
		color: var(--cds-text-helper);
		text-align: center;
		font-size: 0.875rem;
	}

	.no-job-selected {
		display: flex;
		justify-content: center;
		align-items: center;
		padding: 3rem;
		text-align: center;
		color: var(--cds-text-secondary);
	}

	.no-job-selected p {
		margin: 0;
	}

	.monitor-layout {
		display: flex;
		gap: 1.5rem;
	}

	.job-history-panel {
		width: 280px;
		flex-shrink: 0;
		background-color: var(--cds-layer);
		border: 1px solid var(--cds-border-subtle);
		border-radius: 0.5rem;
		padding: 1rem;
		height: fit-content;
	}

	.job-history-header {
		display: flex;
		justify-content: space-between;
		align-items: center;
		margin-bottom: 0.75rem;
	}

	.job-history-header h4 {
		margin: 0;
		font-size: 1rem;
	}

	.clear-selection {
		background: none;
		border: none;
		color: var(--cds-link-primary);
		cursor: pointer;
		font-size: 0.875rem;
		padding: 0;
	}

	.job-history-list {
		list-style: none;
		margin: 0;
		padding: 0;
		display: flex;
		flex-direction: column;
		gap: 0.5rem;
		max-height: 400px;
		overflow-y: auto;
	}

	.job-history-item {
		width: 100%;
		text-align: left;
		border: 1px solid var(--cds-border-subtle);
		border-radius: 0.375rem;
		padding: 0.5rem;
		background: transparent;
		cursor: pointer;
		display: flex;
		flex-direction: column;
		gap: 0.25rem;
	}

	.job-history-item.active {
		border-color: var(--cds-border-interactive);
		background-color: var(--cds-layer-accent);
	}

	.job-history-item__title {
		display: flex;
		justify-content: space-between;
		align-items: center;
		gap: 0.5rem;
		font-weight: 600;
		color: var(--cds-text-primary);
	}

	.job-status-tag {
		font-size: 0.75rem;
		text-transform: capitalize;
		color: var(--cds-text-secondary);
	}

	.job-history-item__timestamp {
		color: var(--cds-text-helper);
	}

	.empty-history {
		margin: 0;
		color: var(--cds-text-secondary);
		font-size: 0.9rem;
	}

	.monitor-content {
		flex: 1;
	}

	/* Responsive adjustments */
	@media (max-width: 768px) {
		.indicator-runner-header {
			flex-direction: column;
			gap: 1.5rem;
			align-items: flex-start;
		}

		.parameters-grid {
			grid-template-columns: 1fr;
		}

		.run-section {
			padding: 1.5rem;
		}

		.monitor-layout {
			flex-direction: column;
		}

		.job-history-panel {
			width: 100%;
		}
	}

	@media (max-width: 480px) {
		.indicator-runner {
			padding: 0 1rem;
		}

		.indicator-title {
			font-size: 1.25rem;
		}
	}
</style>
