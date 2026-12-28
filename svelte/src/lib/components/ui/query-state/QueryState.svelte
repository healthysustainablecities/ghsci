<script lang="ts">
	import type { Snippet } from 'svelte';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import * as m from '#lib/paraglide/messages.js';

	// What a list or a panel says before it has something to show. "Empty" is a claim, so
	// it is made only once the read has answered.
	let {
		loading,
		loadingMessage,
		failed = null,
		onretry,
		empty = false,
		emptyState,
		children
	}: {
		loading: boolean;
		loadingMessage: string;
		/** Why there is nothing to show, for a failed first read. A failed refresh keeps
		 *  what is on screen. */
		failed?: string | null | false;
		onretry?: () => void;
		empty?: boolean;
		emptyState?: Snippet;
		children: Snippet;
	} = $props();
</script>

{#if failed}
	<InlineMessage
		variant="error"
		title={failed}
		actionLabel={onretry && m.try_again()}
		onAction={onretry}
	/>
{:else if loading}
	<LoadingState size="inline" message={loadingMessage} />
{:else if empty}
	{@render emptyState?.()}
{:else}
	{@render children()}
{/if}
