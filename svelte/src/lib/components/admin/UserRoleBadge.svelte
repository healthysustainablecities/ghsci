<script lang="ts">
	// The role, as a badge. The TABLE renders the icon alone, named by the same
	// `roleLabel()`; a detail page has room for the word.
	import { ShieldAlert, ShieldCheck, User } from '@lucide/svelte';
	import { isUnenrolledAdmin, roleLabel, roleTitle, type UserRow } from '#lib/admin/usersTable.js';
	import { Badge } from '#lib/components/ui/badge/index.js';

	let { user }: { user: UserRow } = $props();

	const unenrolled = $derived(isUnenrolledAdmin(user));
</script>

<Badge variant={unenrolled ? 'destructive' : 'outline'} title={roleTitle(user)}>
	{#if unenrolled}
		<ShieldAlert aria-hidden="true" />
	{:else if user.role === 'admin'}
		<ShieldCheck aria-hidden="true" />
	{:else}
		<User aria-hidden="true" />
	{/if}
	{roleLabel(user)}
</Badge>
