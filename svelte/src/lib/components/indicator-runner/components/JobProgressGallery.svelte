<script lang="ts">
	import { onMount } from 'svelte';
	import type { Snippet } from 'svelte';
	import type { JobResponse } from '../../../generated/api';
	import { cleanupJobMonitoring, initializeJobMonitoring, selectJob, useJobsState } from '../stores/job-execution.store.svelte';
	import type { JobFilter } from '../utils/job-filters.utils';
	import { sortJobsByDate } from '../utils/job-status.utils';
	import JobProgressCard from './JobProgressCard.svelte';
	import JobProgressMonitor from './JobProgressMonitor.svelte';

interface JobProgressGalleryProps {
	autoMonitor?: boolean;
	compact?: boolean;
	indicatorIds?: string[];
	filterFn?: JobFilter | null;
	sortFn?: (a: JobResponse, b: JobResponse) => number;
	onSelect?: (job: JobResponse) => void;
	onCancel?: (jobId: string) => void;
	onViewResults?: (jobId: string) => void;
	onComplete?: (job: JobResponse) => void;
	jobSlot?: Snippet<{ job: JobResponse }>;
}

let {
	autoMonitor = true,
	compact = false,
	indicatorIds = [],
	filterFn = null,
	sortFn,
	onSelect,
	onCancel,
	onViewResults,
	onComplete,
	jobSlot
}: JobProgressGalleryProps = $props();

	let jobs = $derived(useJobsState());
	let visibleJobs = $derived.by(() => {
		let list = jobs ?? [];

		if (indicatorIds && indicatorIds.length > 0) {
			list = list.filter((job) => indicatorIds.includes(job.indicator_id));
		}

		if (filterFn) {
			list = list.filter((job, index, jobs) => filterFn(job, { index, jobs }));
		}

		let sorted = [...list];
		if (sortFn) {
			sorted.sort(sortFn);
		} else {
			sorted = sortJobsByDate(sorted);
		}

		return sorted;
	});

	onMount(() => {
		if (!autoMonitor) return;
		initializeJobMonitoring();
		return () => {
			cleanupJobMonitoring();
		};
	});

	function handleJobClick(event: MouseEvent, job: JobResponse): void {
		if (!onSelect) return;
		const target = event.target as HTMLElement | null;
		if (target?.closest('button, a')) {
			return;
		}

		selectJob(job.id);
		onSelect(job);
	}
</script>

{#if visibleJobs.length === 0}
	<div class="gallery-empty">
		<p class="empty-title">No jobs yet</p>
		<span class="empty-description">Run an indicator to see progress here.</span>
	</div>
{:else}
	<div class="job-gallery {compact ? 'compact' : ''}">
		{#each visibleJobs as job (job.id)}
			{#if onSelect}
				<article
					class="job-gallery__item"
					role="button"
					tabindex="0"
					onclick={(event) => handleJobClick(event, job)}
					onkeydown={(event) => {
						if (event.key === 'Enter' || event.key === ' ') {
							event.preventDefault();
							handleJobClick(event as unknown as MouseEvent, job);
						}
					}}
				>
					{#if jobSlot}
						{@render jobSlot({ job })}
					{:else if compact}
						<JobProgressCard job={job} onCancel={onCancel} onViewResults={onViewResults} />
					{:else}
						<JobProgressMonitor
							{job}
							onCancel={onCancel}
							onViewResults={onViewResults}
							onComplete={onComplete}
						/>
					{/if}
				</article>
			{:else}
				<article class="job-gallery__item">
					{#if jobSlot}
						{@render jobSlot({ job })}
					{:else if compact}
						<JobProgressCard job={job} onCancel={onCancel} onViewResults={onViewResults} />
					{:else}
						<JobProgressMonitor
							{job}
							onCancel={onCancel}
							onViewResults={onViewResults}
							onComplete={onComplete}
						/>
					{/if}
				</article>
			{/if}
		{/each}
	</div>
{/if}

<style>
	.job-gallery {
		display: grid;
		grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
		gap: 1.25rem;
	}

	.job-gallery:not(.compact) {
		grid-template-columns: repeat(auto-fit, minmax(480px, 1fr));
	}

	.job-gallery__item {
		outline: none;
		color: var(--cds-text-primary);
	}

	.job-gallery__item[role='button'] {
		cursor: pointer;
	}

	.job-gallery__item[role='button']:focus-visible {
		box-shadow: 0 0 0 2px var(--cds-focus);
		border-radius: 4px;
	}

	.gallery-empty {
		display: flex;
		justify-content: center;
		align-items: center;
		min-height: 220px;
		background: var(--cds-layer-01);
		border: 1px dashed var(--cds-border-strong);
		border-radius: 12px;
		color: var(--cds-text-primary);
		flex-direction: column;
		gap: 0.25rem;
	}

	.empty-title {
		margin: 0;
		font-size: 1.1rem;
		font-weight: 600;
	}

	.empty-description {
		display: block;
		margin-top: 0.25rem;
		color: var(--cds-text-secondary);
	}
</style>
