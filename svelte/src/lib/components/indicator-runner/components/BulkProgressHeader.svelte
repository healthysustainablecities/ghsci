<script lang="ts">
	import { ProgressBar, Tag } from 'carbon-components-svelte';
	import { getBulkProgress } from '../stores/job-execution.store.svelte';

	interface Props {
		jobIds: string[];
	}

	let { jobIds }: Props = $props();

	// Get bulk progress information reactively
	let bulkProgress = $derived(getBulkProgress(jobIds));
</script>

<div class="bulk-progress-header">
	<div class="header-content">
		<div class="progress-summary">
			<div class="progress-stats">
				<span class="stat">
					<strong>{bulkProgress.completed}</strong> completed
				</span>
				{#if bulkProgress.failed && bulkProgress.failed > 0}
					<span class="stat failed">
						<strong>{bulkProgress.failed}</strong> failed
					</span>
				{/if}
			</div>

			<div class="overall-status">
				{#if bulkProgress.allComplete}
					<Tag type="green">All Complete</Tag>
				{:else if bulkProgress.hasActiveJobs}
					<Tag type="blue">Running</Tag>
				{:else}
					<Tag type="gray">Waiting</Tag>
				{/if}
			</div>
		</div>

		<div class="progress-bar-container">
			<ProgressBar
				value={bulkProgress.progress}
				max={1}
				labelText="{Math.round(bulkProgress.progress * 100)}% complete"
			/>
		</div>
	</div>
</div>

<style>
	.bulk-progress-header {
		background: var(--cds-layer-01);
		border: 1px solid var(--cds-border-subtle);
		border-radius: 12px;
		margin-bottom: 2rem;
		box-shadow: 0 8px 24px rgba(0, 0, 0, 0.5);
		padding: 1.25rem;
		color: var(--cds-text-primary);
	}

	.header-content {
		max-width: 800px;
	}

	.progress-summary {
		display: flex;
		justify-content: space-between;
		align-items: center;
		margin-bottom: 1rem;
		flex-wrap: wrap;
		gap: 1rem;
	}

	.progress-stats {
		display: flex;
		gap: 1rem;
		align-items: center;
		flex-wrap: wrap;
	}

	.stat {
		font-size: 0.9rem;
		color: var(--cds-text-secondary);
	}

	.stat.failed {
		color: var(--cds-text-error);
	}

	.stat strong {
		color: var(--cds-text-primary);
		font-weight: 600;
	}

	.progress-bar-container {
		margin-top: 0.5rem;
	}
</style>
