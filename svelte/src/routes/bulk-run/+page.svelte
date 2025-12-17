<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/stores';
	import { Button, InlineNotification } from 'carbon-components-svelte';
	import { ArrowLeft } from 'carbon-icons-svelte';

import {
	IndicatorRunner,
	runBulkIndicators,
	useJobsState
} from '$lib/components/indicator-runner';
	import BulkProgressHeader from '$lib/components/indicator-runner/components/BulkProgressHeader.svelte';
	import { indicatorsStore } from '$lib/stores/indicators.svelte';

	import type { components } from '$lib/types/api';
	type IndicatorSchema = components['schemas']['IndicatorSchema'];

	// Parse URL parameters
	let indicatorIds = $derived(() => {
		const urlParams = $page.url.searchParams;
		const ids = urlParams.get('indicators');
		return ids ? ids.split(',') : [];
	});

	// Get selected indicators from store
	let selectedIndicators = $derived(() => {
		return indicatorIds
			.map((id) => indicatorsStore.getSchema(id))
			.filter((indicator): indicator is IndicatorSchema => indicator !== null);
	});

	// Reactive state
	let bulkJobIds = $state<string[]>([]);
	let isRunning = $state(false);
	let hasStarted = $state(false);
	let error = $state<string | null>(null);

	// Get current project settings (placeholder - should come from settings store)
	let currentSettings = $derived({
		// Example settings structure - would be populated from actual settings store
		network: { type: 'service', service_url: 'osmnx' },
		population: { type: 'service', service_url: 'ghspop' }
		// ... other settings
	});

	// Computed values
	let jobList = $derived(useJobsState());

	let allComplete = $derived(() => {
		if (bulkJobIds.length === 0) return false;
		return bulkJobIds.every((jobId) => {
			const job = jobList.find((j) => j.id === jobId);
			return job && ['completed', 'failed', 'cancelled'].includes(job.status);
		});
	});

	let completedCount = $derived(() => {
		return bulkJobIds.filter((jobId) => {
			const job = jobList.find((j) => j.id === jobId);
			return job && job.status === 'completed';
		}).length;
	});

	// Redirect if no indicators selected
	$effect(() => {
		if (indicatorIds.length === 0 && !hasStarted) {
			goto('/results');
		}
	});

	// Handle bulk execution
	async function handleStartBulkRun() {
		if (selectedIndicators.length === 0 || isRunning) return;

		isRunning = true;
		hasStarted = true;
		error = null;

		try {
			const selectedIds = selectedIndicators.map((indicator) => indicator.id);

			// Build parameters map from indicators store
			const parametersMap: Record<string, Record<string, unknown>> = {};
			for (const indicatorId of selectedIds) {
				parametersMap[indicatorId] = indicatorsStore.getParams(indicatorId);
			}

			bulkJobIds = await runBulkIndicators(selectedIds, currentSettings, parametersMap);
		} catch (err) {
			error = err instanceof Error ? err.message : 'Failed to start bulk execution';
			console.error('Bulk run failed:', err);
		} finally {
			isRunning = false;
		}
	}

	// Handle navigation back
	function handleGoBack() {
		goto('/results');
	}

	// Handle completion of all jobs
	$effect(() => {
		if (allComplete && hasStarted && bulkJobIds.length > 0) {
			// Could show completion notification or redirect
			console.log('All bulk jobs completed');
		}
	});
</script>

<div class="bulk-run-page">
	<!-- Header -->
	<div class="page-header">
		<Button kind="ghost" size="small" on:click={handleGoBack} aria-label="Go back to indicators">
			<ArrowLeft size={16} />
			Back to Indicators
		</Button>

		{#if !hasStarted}
			<div class="run-setup">
				<h1>Run Multiple Indicators</h1>
				<p>
					Execute {selectedIndicators.length} indicator{selectedIndicators.length !== 1 ? 's' : ''} simultaneously
				</p>

				<div class="selected-indicators-list">
					<h3>Selected Indicators:</h3>
					<ul>
						{#each selectedIndicators as indicator}
							<li>{indicator.name || indicator.id}</li>
						{/each}
					</ul>
				</div>

				<Button
					kind="primary"
					size="lg"
					on:click={handleStartBulkRun}
					disabled={isRunning || selectedIndicators.length === 0}
					aria-label="Start running all selected indicators"
				>
					{#if isRunning}
						Starting...
					{:else}
						Start Bulk Execution
					{/if}
				</Button>
			</div>
		{:else}
			<!-- Progress Header -->
			<BulkProgressHeader jobIds={bulkJobIds} />
		{/if}
	</div>

	<!-- Error Display -->
	{#if error}
		<InlineNotification
			kind="error"
			title="Bulk Execution Error"
			subtitle={error}
			hideCloseButton
		/>
	{/if}

	<!-- Running Indicators Grid -->
	{#if hasStarted && bulkJobIds.length > 0}
		<div class="bulk-indicators-grid">
			{#each bulkJobIds as jobId, index}
				{@const indicator = selectedIndicators[index]}
				{#if indicator}
					<div class="indicator-runner-wrapper">
						<IndicatorRunner
							{indicator}
							parameters={{}}
							compact={true}
							onJobComplete={(job) => {
								console.log(`Job ${job.id} completed with status: ${job.status}`);
							}}
						/>
					</div>
				{/if}
			{/each}
		</div>
	{/if}

	<!-- Completion Message -->
	{#if allComplete && hasStarted}
		<div class="completion-message">
			<InlineNotification
				kind="success"
				title="Bulk Execution Complete"
				subtitle="All {completedCount} indicators have finished processing. Check the job history for results."
				hideCloseButton
			/>

			<div class="completion-actions">
				<Button kind="primary" on:click={() => goto('/jobs')} aria-label="View job history">
					View Job History
				</Button>
				<Button kind="secondary" on:click={handleGoBack} aria-label="Run more indicators">
					Run More Indicators
				</Button>
			</div>
		</div>
	{/if}
</div>

<style>
	.bulk-run-page {
		padding: 1.5rem;
		max-width: 1400px;
		margin: 0 auto;
	}

	.page-header {
		margin-bottom: 2rem;
	}

	.run-setup {
		margin-top: 1.5rem;
		padding: 2rem;
		background: var(--cds-layer-01);
		border: 1px solid var(--cds-border-subtle-01);
		border-radius: 4px;
	}

	.run-setup h1 {
		margin: 0 0 0.5rem 0;
		font-size: 1.75rem;
		font-weight: 600;
		color: var(--cds-text-primary);
	}

	.run-setup > p {
		margin: 0 0 1.5rem 0;
		color: var(--cds-text-secondary);
	}

	.selected-indicators-list {
		margin-bottom: 1.5rem;
	}

	.selected-indicators-list h3 {
		margin: 0 0 0.5rem 0;
		font-size: 1rem;
		font-weight: 600;
		color: var(--cds-text-primary);
	}

	.selected-indicators-list ul {
		margin: 0;
		padding-left: 1.5rem;
		list-style-type: disc;
	}

	.selected-indicators-list li {
		margin-bottom: 0.25rem;
		color: var(--cds-text-secondary);
	}

	.bulk-indicators-grid {
		display: grid;
		grid-template-columns: repeat(auto-fill, minmax(450px, 1fr));
		gap: 1.5rem;
		margin-top: 2rem;
	}

	.indicator-runner-wrapper {
		min-height: 0; /* Allow shrinking */
	}

	.completion-message {
		margin-top: 2rem;
		padding: 1.5rem;
		background: var(--cds-layer-01);
		border: 1px solid var(--cds-border-subtle-01);
		border-radius: 4px;
	}

	.completion-actions {
		display: flex;
		gap: 1rem;
		margin-top: 1rem;
		justify-content: center;
	}

	/* Responsive design */
	@media (max-width: 768px) {
		.bulk-run-page {
			padding: 1rem;
		}

		.bulk-indicators-grid {
			grid-template-columns: 1fr;
			gap: 1rem;
		}

		.completion-actions {
			flex-direction: column;
			align-items: stretch;
		}
	}

	@media (max-width: 480px) {
		.run-setup {
			padding: 1rem;
		}

		.run-setup h1 {
			font-size: 1.5rem;
		}
	}
</style>
