<script lang="ts">
	import { ProgressStep, Tag } from 'carbon-components-svelte';

	interface ExecutionStageStepProps {
		label: string;
		timestamp?: string;
		message?: string | null;
		complete?: boolean;
		current?: boolean;
		invalid?: boolean;
		compact?: boolean;
	}

	let {
		label,
		timestamp,
		message,
		complete = false,
		current = false,
		invalid = false,
		compact = false
	}: ExecutionStageStepProps = $props();
</script>

<ProgressStep
	class="stage-step-host"
	{complete}
	{current}
	{invalid}
	description={message ?? ''}
	let:props
>
	<div class="stage-step">
		<Tag style="flex: 0 0 auto;font-weight: bold;" size="sm" type={complete ? 'green' : current ? 'blue' : 'gray'}>{label}</Tag>
		{#if message}
			<div class="stage-message">{message}</div>
		{/if}
		<div class="stage-timestamp">{timestamp}</div>
	</div>
</ProgressStep>

<style>
	.stage-step {
		display: flex;
		flex-direction: row;
		width: 650px;
	}


	.stage-message {
        color: white;
        margin-left: 1.75rem;
		font-size: 0.85rem;
		align-self: center;
        flex: 1 1 auto;
        min-width: 0;
	}

	.stage-timestamp {
		font-size: 0.65rem;
		color: lightgray;
		white-space: nowrap;
		text-align: right;
        float: right;
        min-width: 0;
		align-self: center;
        flex: 0 0 auto;
	}
</style>
