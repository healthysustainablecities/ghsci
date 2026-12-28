<script lang="ts">
	import ApproveEmailsForm from '#lib/components/admin/ApproveEmailsForm.svelte';
	import InvitationsPanel from '#lib/components/admin/InvitationsPanel.svelte';
	import * as m from '#lib/paraglide/messages.js';

	// Bumping the key remounts the panel, which reloads its list.
	let refresh = $state(0);
</script>

<svelte:head>
	<title>{m.settings_page_title({ section: m.admin_invitations() })}</title>
</svelte:head>

<div class="space-y-8">
	<ApproveEmailsForm onapproved={() => refresh++} />
	{#key refresh}
		<InvitationsPanel />
	{/key}
</div>
