<script lang="ts">
	import { ProgressIndicator } from 'carbon-components-svelte';
	import type { JobTimelineEvent } from '../types/local.types';
	import { jobStatusUtils } from '../utils/job-status.utils';
	import ExecutionStageStep from './ExecutionStageStep.svelte';

	interface Props {
		events: JobTimelineEvent[];
		currentStatus?: string | null;
		compact?: boolean;
	}

	let { events, currentStatus, compact = false }: Props = $props();

	const normalizedEvents = $derived(events ?? []);
	const currentIndex = $derived(Math.max(normalizedEvents.length - 1, 0));
	const jobFailed = $derived((currentStatus ?? '').toLowerCase() === 'failed');

	function getStepLabel(event: JobTimelineEvent): string {
		if (event.step) return event.step.replaceAll('_', ' ');
		if (event.status) return jobStatusUtils.getStatusLabel(event.status);
		return 'Update';
	}

	function formatTimestamp(timestamp?: string | null): string {
		if (!timestamp) return '';
		try {
			return new Date(timestamp).toLocaleTimeString();
		} catch {
			return timestamp ?? '';
		}
	}

	function getStepState(index: number, eventStatus?: string | null): {
		complete: boolean;
		current: boolean;
		invalid: boolean;
	} {
		const normalized = (eventStatus ?? '').toLowerCase();

		if (normalized === 'failed' || normalized === 'error') {
			return { complete: false, current: false, invalid: true };
		}

		if (index < currentIndex) {
			return { complete: true, current: false, invalid: false };
		}

		if (index === currentIndex) {
			if (jobFailed) {
				return { complete: false, current: false, invalid: true };
			}

			const terminal = jobStatusUtils.isTerminal(currentStatus || '');
			return {
				complete: terminal,
				current: !terminal,
				invalid: false
			};
		}

		return { complete: false, current: false, invalid: false };
	}
</script>

{#if normalizedEvents.length === 0}
	<p class="no-events">No events reported yet.</p>
{:else}
	<ProgressIndicator class="stages-indicator stages-indicator--compact" currentIndex={currentIndex} preventChangeOnClick vertical>
		{#each normalizedEvents as event, index}
			{@const state = getStepState(index, event.status)}
			<ExecutionStageStep
				label={getStepLabel(event)}
				timestamp={formatTimestamp(event.timestamp)}
				message={event.message}
				complete={state.complete}
				current={state.current}
				invalid={state.invalid}
				compact={compact}
			/>
		{/each}
	</ProgressIndicator>
{/if}

<style>
	.no-events {
		margin: 0;
		color: var(--cds-text-helper);
		font-size: 0.9rem;
	}

    :global(.stages-indicator .bx--progress-step) {
        width: 100%;
        display: flex;
        flex-direction: column;
        margin: 0px;
        padding: 0px;
        align-items: center;
    }


	:global(.stages-indicator .bx--progress-step-button) {
		width: 100%;
		display: flex;
		align-items: center;
		justify-content: flex-start;
		gap: 0.75rem;
	}

	/* :global(.stages-indicator .bx--progress-line) {} */
</style>
