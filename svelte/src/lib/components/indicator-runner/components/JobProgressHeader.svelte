<script lang="ts">
	import { Tag } from 'carbon-components-svelte';
	import type { JobResponse } from '../../../generated/api';
	import type { JobStatusType } from '../types/local.types';
	import { formatDuration, jobStatusUtils } from '../utils/job-status.utils';

	const tagToneMap: Record<JobStatusType, 'green' | 'purple' | 'red' | 'gray'> = {
		success: 'green',
		warning: 'purple',
		error: 'red',
		info: 'gray'
	};

	interface Props {
		job: JobResponse;
	}

	let { job }: Props = $props();

	let executionTime = $derived(formatDuration(job.startedAt, job.finishedAt));
	let tagTone = $derived(tagToneMap[jobStatusUtils.getStatusType(job.status)]);
</script>

<div class="job-progress-header">
	<div class="job-progress-header__info">
		<span>{job.indicator_id}</span>
		<Tag type={tagTone} size="sm">{jobStatusUtils.getStatusLabel(job.status)}</Tag>
	</div>

	{#if job.startedAt}
		<div class="job-progress-header__meta">
			<span>{jobStatusUtils.isTerminal(job.status) ? 'Total time' : 'Running for'}</span>
			<span>{executionTime}</span>
		</div>
	{/if}
</div>

<style>
	.job-progress-header {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: 1rem;
	}

	.job-progress-header__info {
		display: flex;
		align-items: center;
		gap: 0.75rem;
		font-weight: 600;
		color: var(--cds-text-primary);
	}

	.job-progress-header__meta {
		margin-left: auto;
		display: flex;
		align-items: center;
		gap: 0.5rem;
		font-size: 0.85rem;
		color: var(--cds-text-secondary);
		text-align: right;
	}
</style>
