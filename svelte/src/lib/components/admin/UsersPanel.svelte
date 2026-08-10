<script lang="ts">
	import { toast } from 'svelte-sonner';
	import { withRecentMfa } from '$lib/admin/recentMfa.svelte';
	import { api } from '$lib/api/client';
	import { problemMessage } from '$lib/api/submit';
	import { authStore } from '$lib/stores/auth.svelte';
	import { Button } from '$lib/components/ui/button';
	import { ConfirmDialog } from '$lib/components/ui/confirm-dialog';
	import { InlineMessage } from '$lib/components/ui/inline-message';
	import { formatDateTime } from '$lib/utils';
	import UserDeletionProgress from '$lib/components/admin/UserDeletionProgress.svelte';
	import UserProjects from '$lib/components/admin/UserProjects.svelte';

	// Users, and the four things an administrator does to them: enable/disable,
	// promote/demote, move their projects to somebody else, and close the account.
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
		created_at: string;
		last_login_at: string | null;
		totp_confirmed: boolean;
	};

	let users = $state<UserRow[]>([]);
	let cursor = $state<string | null>(null);
	let error = $state<string | null>(null);
	let busy = $state<string | null>(null);
	//: Which row has its project list open. One at a time: the list is a query
	//: per user, and an administrator is looking at one account, not all of them.
	let expanded = $state<string | null>(null);

	// Closing an account has no undo, so it takes a typed confirmation of the
	// address: a row in a table is not something anybody can sanity-check.
	let confirmOpen = $state(false);
	let target = $state<UserRow | null>(null);
	// Deletions to follow. Finished ones are dropped after they report `done`:
	// the operation outlives the account, but a card that says "Deleted" forever
	// just accumulates down the page over a long administration session.
	let operations = $state<string[]>([]);

	export async function load(append = false) {
		const { data, error: err } = await api.GET('/api/v1/admin/users', {
			params: { query: (append && cursor ? { cursor } : {}) as never }
		});
		if (err) {
			error = problemMessage(err, 'Could not load users.');
			return;
		}
		// `next_cursor` is optional and permanently null: this list is no longer
		// paged, it arrives whole. The field survives one release so a cached
		// bundle of THIS file keeps gating "Load more" on a falsy value instead
		// of re-fetching page one and appending duplicate rows.
		const page = data as { items: UserRow[]; next_cursor?: string | null };
		users = append ? [...users, ...page.items] : page.items;
		cursor = page.next_cursor ?? null;
	}

	$effect(() => {
		void load();
	});

	async function patch(user: UserRow, body: Record<string, string>) {
		error = null;
		busy = user.id;
		// Role and status changes need recent MFA (§4.9). `withRecentMfa` prompts
		// and retries rather than making the administrator sign out and back in.
		const { error: err } = await withRecentMfa(() =>
			api.PATCH('/api/v1/admin/users/{user_id}', {
				params: { path: { user_id: user.id } },
				body: body as never
			})
		);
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
		const { data, error: err } = await withRecentMfa(() =>
			api.DELETE('/api/v1/admin/users/{user_id}', {
				params: { path: { user_id: user.id } },
				body: { confirm_email: user.email } as never
			})
		);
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

	async function finished(operationId: string) {
		operations = operations.filter((id) => id !== operationId);
		await load();
	}
</script>

<section class="space-y-4">
	<div class="flex items-baseline justify-between">
		<h2 class="text-lg font-medium">Users</h2>
		<span class="text-muted-foreground text-xs">
			{users.length}
			{cursor ? 'loaded' : 'total'}
		</span>
	</div>

	{#if error}
		<InlineMessage variant="error" title={error} />
	{/if}

	{#each operations as operationId (operationId)}
		<UserDeletionProgress {operationId} onfinished={() => finished(operationId)} />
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
						<td class="px-3 py-2">
							<span class="capitalize">{user.role}</span>
							{#if user.role === 'admin' && !user.totp_confirmed}
								<!-- Not decoration. An administrator without confirmed TOTP is
									 refused by `require_admin` on every admin route, so this row
									 looks like a working administrator and is not one. -->
								<span class="text-destructive ml-1 text-xs">no TOTP</span>
							{/if}
						</td>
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
									variant="ghost"
									size="sm"
									class="text-muted-foreground"
									aria-expanded={expanded === user.id}
									onclick={() => (expanded = expanded === user.id ? null : user.id)}
								>
									Projects
								</Button>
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
					{#if expanded === user.id}
						<tr class="bg-muted/30 border-t">
							<td colspan="5" class="px-3 py-3">
								<UserProjects
									userId={user.id}
									email={user.email}
									candidates={users.filter((u) => u.id !== user.id && u.status === 'active')}
								/>
							</td>
						</tr>
					{/if}
				{/each}
			</tbody>
		</table>
	</div>

	{#if cursor}
		<Button variant="outline" size="sm" onclick={() => load(true)}>Load more</Button>
	{/if}
</section>

<ConfirmDialog
	bind:open={confirmOpen}
	title={`Delete ${target?.email ?? ''}?`}
	description="This permanently deletes the account, every project it owns, and all of their data and uploads. It cannot be undone, and once started it cannot be cancelled. Type the address to confirm."
	confirmLabel="Delete account"
	requireText={target?.email ?? ''}
	onconfirm={confirmDelete}
/>
