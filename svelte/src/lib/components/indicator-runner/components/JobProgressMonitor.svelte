<script lang="ts">
	import { Button, InlineNotification, ProgressBar, Tile } from 'carbon-components-svelte';
	import { jobStreamStatus } from '../stores/job-execution.store.svelte';
	import type { JobProgressMonitorProps, JobTimelineEvent } from '../types/local.types';
	import { jobStatusUtils } from '../utils/job-status.utils';
	import ExecutionStages from './ExecutionStages.svelte';
	import JobActionButtons from './JobActionButtons.svelte';
	import JobProgressHeader from './JobProgressHeader.svelte';

	// Props using Svelte 5 runes
	let { job, onComplete, onCancel, onViewResults }: JobProgressMonitorProps = $props();

	const streamBannerCopy = {
		connecting: {
			title: 'Connecting to live updates',
			subtitle: 'Listening for progress events…',
			kind: 'info' as const
		},
		error: {
			title: 'Live updates paused',
			subtitle: 'Retrying automatically. Progress may be out of date.',
			kind: 'warning' as const
		}
	};

let streamStatus = $derived(jobStreamStatus);
	let streamBanner = $derived(streamBannerCopy[streamStatus] ?? null);
	let timeline = $derived(buildTimeline(job));
	let latestProgress = $derived(getLatestProgress(job, timeline));
	let isCompleted = $derived(jobStatusUtils.isTerminal(job.status));
let lastCompletionSignature = $state<string | null>(null);
let showStages = $state(false);
const stagesPanelId = $derived(() => `stages-${job.id ?? 'current'}`);

	// Effects for completion callback
	$effect(() => {
	const signature = getCompletionSignature(job);

	if (!isCompleted) {
		lastCompletionSignature = null;
		return;
	}

	if (onComplete && signature && signature !== lastCompletionSignature) {
		lastCompletionSignature = signature;
		onComplete(job);
	}
	});

	function buildTimeline(job: JobProgressMonitorProps['job']): JobTimelineEvent[] {
		if (job.events && job.events.length > 0) {
			return job.events.map((event) => ({
				step: event.step || event.status || 'update',
				message: event.message,
				status: event.status,
				timestamp: event.timestamp,
				progress: event.progress
			}));
		}

		return [
			{
				step: job.step || job.status,
				message: job.message,
				status: job.status,
				timestamp: job.lastUpdate || job.startedAt || job.createdAt,
				progress: job.progress ?? 0
			}
		];
	}

	function getLatestProgress(job: JobProgressMonitorProps['job'], events: JobTimelineEvent[]): number {
		if (jobStatusUtils.isTerminal(job.status)) {
			return 1;
		}

		const last = events[events.length - 1];
		return job.progress ?? last?.progress ?? 0;
	}

function getCompletionSignature(job: JobProgressMonitorProps['job']): string | null {
	if (!job.id) return null;
	const timestamp = job.finishedAt ?? job.lastUpdate ?? job.startedAt ?? '';
	return `${job.id}:${job.status}:${timestamp}`;
}
</script>

<Tile>

    <JobProgressHeader {job} />

	<div class="progress-content">
		<ProgressBar
			value={latestProgress}
			max={1}
			labelText="{Math.round(latestProgress * 100)}% complete"
		/>
	</div>

    <div style="display: flex; flex-direction: row; align-items: center; justify-content: space-between; padding: 1.25rem;">
        <div>
            <Button style="text-align: left;" kind="ghost" size="small" on:click={() => (showStages = !showStages)}>
                {showStages ? 'Hide steps' : 'Show steps'}
            </Button>
        </div>
        <div>
            <JobActionButtons {job} onCancel={onCancel} onViewResults={onViewResults} />
        </div>
    </div>


	{#if showStages}
		<div class="stages-container">
			<ExecutionStages id={stagesPanelId} events={timeline} currentStatus={job.status} compact />
		</div>
	{/if}

	{#if job.error}
		<InlineNotification kind="error" title="Job Failed" subtitle={job.error} hideCloseButton />
	{/if}
</Tile>

<style>

    .progress-content {
        background-color: var(--cds-layer-01);

        padding: 1.25rem;
        color: var(--cds-text-primary);
    }
</style>
