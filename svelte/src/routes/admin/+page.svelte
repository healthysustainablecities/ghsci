<script lang="ts">
	// Administration surface (21_MULTI_USER.md §9.3): issue invitations and view
	// users. Every call is admin-gated server-side; the API returns 403 to a
	// non-admin regardless of what the UI shows, so this page composes existing
	// primitives without re-implementing authorization.
	import { onMount } from 'svelte';
	import { toast } from 'svelte-sonner';
	import { api } from '$lib/api/client';
	import { authStore } from '$lib/stores/auth.svelte';
	import { Button } from '$lib/components/ui/button';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { InlineMessage } from '$lib/components/ui/inline-message';

	type UserRow = {
		id: string;
		email: string;
		role: string;
		status: string;
		last_login_at: string | null;
	};

	let users = $state<UserRow[]>([]);
	let email = $state('');
	let role = $state<'member' | 'admin'>('member');
	let inviteUrl = $state<string | null>(null);
	let error = $state<string | null>(null);
	let busy = $state(false);

	async function loadUsers() {
		const { data } = await api.GET('/api/v1/admin/users');
		if (data) users = data as UserRow[];
	}

	onMount(loadUsers);

	async function createInvite(event: SubmitEvent) {
		event.preventDefault();
		error = null;
		inviteUrl = null;
		busy = true;
		const { data, error: err } = await api.POST('/api/v1/admin/invites', {
			body: { email, role, purpose: 'invite' }
		});
		busy = false;
		if (err || !data) {
			error = 'Could not create the invitation (a pending invite may already exist).';
			return;
		}
		inviteUrl = data.invite_url;
		email = '';
		await loadUsers();
	}

	async function copyInvite() {
		if (inviteUrl) {
			await navigator.clipboard.writeText(inviteUrl);
			toast.success('Invite link copied');
		}
	}
</script>

<div class="mx-auto max-w-3xl space-y-8 p-6">
	<h1 class="text-2xl font-semibold">Administration</h1>

	{#if !authStore.isAdmin}
		<InlineMessage variant="error" title="Administrator access required." />
	{:else}
		<section class="space-y-4">
			<h2 class="text-lg font-medium">Invite a user</h2>
			{#if error}
				<InlineMessage variant="error" title={error} />
			{/if}
			{#if inviteUrl}
				<div class="bg-muted flex items-center gap-2 rounded-md p-3">
					<code class="flex-1 truncate text-xs">{inviteUrl}</code>
					<Button variant="outline" size="sm" onclick={copyInvite}>Copy</Button>
				</div>
				<p class="text-muted-foreground text-xs">
					Send this link to the invitee out of band — it is shown only once.
				</p>
			{/if}
			<form class="flex flex-wrap items-end gap-3" onsubmit={createInvite}>
				<div class="space-y-2">
					<Label for="invite-email">Email</Label>
					<Input id="invite-email" type="email" bind:value={email} required />
				</div>
				<div class="space-y-2">
					<Label for="invite-role">Role</Label>
					<select
						id="invite-role"
						bind:value={role}
						class="border-input bg-background h-9 rounded-md border px-3 text-sm"
					>
						<option value="member">Member</option>
						<option value="admin">Administrator</option>
					</select>
				</div>
				<Button type="submit" disabled={busy}>Create invite</Button>
			</form>
		</section>

		<section class="space-y-4">
			<h2 class="text-lg font-medium">Users</h2>
			<div class="overflow-x-auto rounded-md border">
				<table class="w-full text-sm">
					<thead class="bg-muted text-muted-foreground">
						<tr>
							<th class="px-3 py-2 text-left font-medium">Email</th>
							<th class="px-3 py-2 text-left font-medium">Role</th>
							<th class="px-3 py-2 text-left font-medium">Status</th>
							<th class="px-3 py-2 text-left font-medium">Last login</th>
						</tr>
					</thead>
					<tbody>
						{#each users as u (u.id)}
							<tr class="border-t">
								<td class="px-3 py-2">{u.email}</td>
								<td class="px-3 py-2 capitalize">{u.role}</td>
								<td class="px-3 py-2 capitalize">{u.status}</td>
								<td class="text-muted-foreground px-3 py-2">
									{u.last_login_at ? new Date(u.last_login_at).toLocaleDateString() : '—'}
								</td>
							</tr>
						{/each}
					</tbody>
				</table>
			</div>
		</section>
	{/if}
</div>
