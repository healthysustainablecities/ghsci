<script lang="ts">
	import { toast } from 'svelte-sonner';
	import { formatDateTime } from '$lib/admin/datetime';
	import { api } from '$lib/api/client';
	import { problemMessage } from '$lib/api/submit';
	import { authStore } from '$lib/stores/auth.svelte';
	import { Button } from '$lib/components/ui/button';
	import { ConfirmDialog } from '$lib/components/ui/confirm-dialog';
	import { InlineMessage } from '$lib/components/ui/inline-message';
	import UserDeletionProgress from '$lib/components/admin/UserDeletionProgress.svelte';

	// Users, and the three things an administrator does to them: enable/disable,
	// promote/demote, and close the account.
	//
	// Every guard here is a COURTESY. The server refuses a non-admin, the last
	// active administrator and self-deletion regardless of what this renders —
	// disabling a button is a nicer error message, not the enforcement.

	type UserRow = {
		id: string;
		email: string;
		display_name: string | null;
		role: string;
		status: string;
		last_login_at: string | null;
	};

	let users = $state<UserRow[]>([]);
	let error = $state<string | null>(null);
	let busy = $state<string | null>(null);

	// Closing an account has no undo, so it takes a typed confirmation of the
	// address: a row in a table is not something anybody can sanity-check.
	let confirmOpen = $state(false);
	let target = $state<UserRow | null>(null);
	// Operations to follow. Kept after completion — the status resource outlives
	// the account, and whoever pressed the button should see it finish.
	let operations = $state<string[]>([]);

	export async function load() {
		const { data, error: err } = await api.GET('/api/v1/admin/users');
		if (err) {
			error = problemMessage(err, 'Could not load users.');
			return;
		}
		users = (data ?? []) as UserRow[];
	}

	$effect(() => {
		void load();
	});

	async function patch(user: UserRow, body: Record<string, string>) {
		error = null;
		busy = user.id;
		const { error: err } = await api.PATCH('/api/v1/admin/users/{user_id}', {
			params: { path: { user_id: user.id } },
			body: body as never
		});
		busy = null;
		if (err) {
			// Typed RFC 9457, not a catch-all string: "you cannot demote the last
			// administrator" is the whole message, and the server already wrote it.
			error = problemMessage(err, 'Could not update that user.');
			return;
		}
		await load();
	}

	function askDelete(user: UserRow) {
		target = user;
		confirmOpen = true;
	}

	async function confirmDelete() {
		const user = target;
		if (!user) return;
		error = null;
		busy = user.id;
		const { data, error: err } = await api.DELETE('/api/v1/admin/users/{user_id}', {
			params: { path: { user_id: user.id } },
			body: { confirm_email: user.email } as never
		});
		busy = null;
		if (err || !data) {
			error = problemMessage(err, 'Could not start that deletion.');
			return;
		}
		// 202. The account is ALREADY frozen — disabled, sessions revoked — and
		// the rest runs in the background.
		operations = [...operations, data.operation_id];
		toast.success(`Deleting ${user.email}. This cannot be undone or cancelled.`);
		await load();
	}
</script>

<section class="space-y-4">
	<div class="flex items-baseline justify-between">
		<h2 class="text-lg font-medium">Users</h2>
		<span class="text-muted-foreground text-xs">{users.length} total</span>
	</div>

	{#if error}
		<InlineMessage variant="error" title={error} />
	{/if}

	{#each operations as operationId (operationId)}
		<UserDeletionProgress {operationId} onfinished={load} />
	{/each}

	<div class="overflow-x-auto rounded-md border">
		<table class="w-full text-sm">
			<thead class="bg-muted text-muted-foreground">
				<tr>
					<th class="px-3 py-2 text-left font-medium">Email</th>
					<th class="px-3 py-2 text-left font-medium">Role</th>
					<th class="px-3 py-2 text-left font-medium">Status</th>
					<th class="px-3 py-2 text-left font-medium">Last login</th>
					<th class="px-3 py-2 text-right font-medium">Actions</th>
				</tr>
			</thead>
			<tbody>
				{#each users as user (user.id)}
					{@const isSelf = user.id === authStore.user?.id}
					<tr class="border-t">
						<td class="px-3 py-2">
							{user.email}
							{#if isSelf}
								<span class="text-muted-foreground ml-1 text-xs">(you)</span>
							{/if}
						</td>
						<td class="px-3 py-2 capitalize">{user.role}</td>
						<td class="px-3 py-2">
							<span
								class={user.status === 'active' ? 'capitalize' : 'text-muted-foreground capitalize'}
							>
								{user.status}
							</span>
						</td>
						<td class="text-muted-foreground px-3 py-2">
							{formatDateTime(user.last_login_at)}
						</td>
						<td class="px-3 py-2">
							<div class="flex justify-end gap-1">
								<Button
									variant="outline"
									size="sm"
									disabled={busy === user.id || isSelf}
									onclick={() =>
										patch(user, { status: user.status === 'active' ? 'disabled' : 'active' })}
								>
									{user.status === 'active' ? 'Disable' : 'Enable'}
								</Button>
								<Button
									variant="outline"
									size="sm"
									disabled={busy === user.id || isSelf}
									onclick={() => patch(user, { role: user.role === 'admin' ? 'member' : 'admin' })}
								>
									{user.role === 'admin' ? 'Demote' : 'Promote'}
								</Button>
								<Button
									variant="ghost"
									size="sm"
									class="text-muted-foreground hover:text-destructive"
									disabled={busy === user.id || isSelf}
									onclick={() => askDelete(user)}
								>
									Delete
								</Button>
							</div>
						</td>
					</tr>
				{/each}
			</tbody>
		</table>
	</div>
</section>

<ConfirmDialog
	bind:open={confirmOpen}
	title={`Delete ${target?.email ?? ''}?`}
	description="This permanently deletes the account, every project it owns, and all of their data and uploads. It cannot be undone, and once started it cannot be cancelled. Type the address to confirm."
	confirmLabel="Delete account"
	requireText={target?.email ?? ''}
	onconfirm={confirmDelete}
/>
