<script lang="ts">
	import { Button } from 'carbon-components-svelte';
	import type { JobResponse } from '../../../generated/api';
	import { jobStatusUtils } from '../utils/job-status.utils';

	interface Props {
		job: JobResponse;
		onCancel?: (jobId: string) => void;
		onViewResults?: (jobId: string) => void;
	}

	let { job, onCancel, onViewResults }: Props = $props();

	// Reactive computations using Svelte 5 runes
	let canCancel = $derived(jobStatusUtils.canCancel(job.status));
	let hasResults = $derived(job.outputs && Object.keys(job.outputs).length > 0);
</script>

{#if canCancel || hasResults}
	<div class="job-action-buttons">
		{#if canCancel}
			<Button kind="secondary" size="small" on:click={() => onCancel?.(job.id)}>
				Cancel Job
			</Button>
		{/if}

		{#if hasResults}
			<Button kind="primary" size="small" on:click={() => onViewResults?.(job.id)}>
                View
			</Button>
		{/if}
	</div>
{/if}
