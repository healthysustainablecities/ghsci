<script lang="ts">
	import ApproveEmailsForm from '#lib/components/admin/ApproveEmailsForm.svelte';
	import InvitationsPanel from '#lib/components/admin/InvitationsPanel.svelte';

	// Bumping the key remounts the panel, which reloads its list.
	let refresh = $state(0);
</script>

<div class="space-y-8">
	<ApproveEmailsForm onapproved={() => refresh++} />
	{#key refresh}
		<InvitationsPanel />
	{/key}
</div>
