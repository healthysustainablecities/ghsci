<script lang="ts">
	import ConfirmDialog from './ConfirmDialog.svelte';
	import type { ConfirmedAction } from './confirmedAction.svelte.js';

	let { action }: { action: ConfirmedAction } = $props();
</script>

{#if action.pending}
	{const { title, description, confirmLabel, requireText } = $derived(action.pending)}
	<ConfirmDialog
		bind:open={action.open}
		{title}
		{description}
		{confirmLabel}
		{requireText}
		onconfirm={() => void action.confirm()}
	/>
{/if}
