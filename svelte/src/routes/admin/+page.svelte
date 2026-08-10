<script lang="ts">
	// Administration (21_MULTI_USER.md §9.3). Composition only: every call is
	// admin-gated server-side, so this page arranges panels rather than
	// re-implementing authorization. The `isAdmin` check below decides what to
	// draw, never what is permitted.
	import { authStore } from '$lib/stores/auth.svelte';
	import { InlineMessage } from '$lib/components/ui/inline-message';
	import AccessRequestsPanel from '$lib/components/admin/AccessRequestsPanel.svelte';
	import InvitationsPanel from '$lib/components/admin/InvitationsPanel.svelte';
	import UsersPanel from '$lib/components/admin/UsersPanel.svelte';
</script>

<div class="mx-auto max-w-4xl space-y-10 p-6">
	<h1 class="text-2xl font-semibold">Administration</h1>

	{#if !authStore.isAdmin}
		<InlineMessage variant="error" title="Administrator access required." />
	{:else}
		<AccessRequestsPanel />
		<InvitationsPanel />
		<UsersPanel />
	{/if}
</div>
