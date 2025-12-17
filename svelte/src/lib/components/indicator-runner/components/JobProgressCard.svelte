<script lang="ts">
	import { InlineNotification, ProgressBar, Tag, Tile } from 'carbon-components-svelte';
	import type { JobResponse } from '../../../generated/api';
	import type { JobStatusType } from '../types/local.types';
	import { formatDate, formatDuration, jobStatusUtils } from '../utils/job-status.utils';
	import JobActionButtons from './JobActionButtons.svelte';

	const tagToneMap: Record<JobStatusType, 'green' | 'purple' | 'red' | 'gray'> = {
		success: 'green',
		warning: 'purple',
		error: 'red',
		info: 'gray'
	};

	interface JobProgressCardProps {
		job: JobResponse;
		onCancel?: (jobId: string) => void;
		onViewResults?: (jobId: string) => void;
	}

	let { job, onCancel, onViewResults }: JobProgressCardProps = $props();

	let progressValue = $derived(job.progress ?? (jobStatusUtils.isTerminal(job.status) ? 1 : 0));
	let lastUpdated = $derived(formatDate(job.lastUpdate || job.finishedAt || job.startedAt || null));
	let durationLabel = $derived(formatDuration(job.startedAt || null, job.finishedAt || null));
	let tagTone = $derived(tagToneMap[jobStatusUtils.getStatusType(job.status)]);
</script>

<Tile class="job-card">
	<header>
		<div>
			<span>Indicator</span>
			<h5>{job.indicator_id}</h5>
		</div>
		<Tag type={tagTone} size="sm">{jobStatusUtils.getStatusLabel(job.status)}</Tag>
	</header>

	<div>
		<div>
			<span>{Math.round(progressValue * 100)}% complete</span>
			{#if job.startedAt}
				<span>
					{jobStatusUtils.isTerminal(job.status) ? 'Duration' : 'Elapsed'}: {durationLabel}
				</span>
			{/if}
		</div>
		<ProgressBar
			value={progressValue}
			max={1}
			labelText="{Math.round(progressValue * 100)}% complete"
		/>
	</div>

	<div >
		<small>Created: {formatDate(job.createdAt || null)}</small>
		<small>Last update: {lastUpdated}</small>
	</div>

	{#if job.error}
		<InlineNotification
			kind="error"
			title="Job Failed"
			subtitle={job.error}
			hideCloseButton
			class="job-card__error"
		/>
	{/if}

	<JobActionButtons {job} onCancel={onCancel} onViewResults={onViewResults} />
</Tile>

<style>
	:global(.job-card) {
		background: var(--cds-layer-01);
		border-color: var(--cds-border-subtle-02);
		box-shadow: 0 6px 24px rgba(0, 0, 0, 0.45);
		color: var(--cds-text-primary);
	}

	:global(.job-card header) {
		border-color: var(--cds-border-subtle);
	}

	:global(.job-card h5),
	:global(.job-card h5 + span),
	:global(.job-card span),
	:global(.job-card small) {
		color: var(--cds-text-primary);
	}

	:global(.job-card small) {
		color: var(--cds-text-secondary);
	}
</style>
