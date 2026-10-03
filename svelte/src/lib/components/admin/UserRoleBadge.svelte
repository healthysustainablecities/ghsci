<script lang="ts">
	// The role, as a badge. The TABLE renders the icon alone — two roles, one on
	// nearly every row, so the word was a column of width restating the shield —
	// but a detail page has room for the name, and an administrator reading one
	// account should not have to decode an icon.
	//
	// Both surfaces share `roleLabel()`, so the accessible name in the table and
	// the visible text here are the same string.
	import { ShieldAlert, ShieldCheck, User } from '@lucide/svelte';
	import { roleLabel, roleTitle, type UserRow } from '#lib/admin/usersTable.js';
	import { Badge } from '#lib/components/ui/badge/index.js';

	let { user }: { user: UserRow } = $props();

	const isAdmin = $derived(user.role === 'admin');
	const unenrolled = $derived(isAdmin && !user.totp_confirmed);
</script>

<Badge variant={unenrolled ? 'destructive' : 'outline'} title={roleTitle(user)}>
	{#if unenrolled}
		<ShieldAlert aria-hidden="true" />
	{:else if isAdmin}
		<ShieldCheck aria-hidden="true" />
	{:else}
		<User aria-hidden="true" />
	{/if}
	{roleLabel(user)}
</Badge>
