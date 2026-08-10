<script lang="ts">
	import { toast } from 'svelte-sonner';
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { withRecentMfa } from '$lib/admin/recentMfa.svelte';
	import { STATUS_LABELS, displayStatus, type UserRow } from '$lib/admin/usersTable';
	import { api } from '$lib/api/client';
	import { problemMessage } from '$lib/api/submit';
	import { authStore } from '$lib/stores/auth.svelte';
	import { Button } from '$lib/components/ui/button';
	import { ConfirmDialog } from '$lib/components/ui/confirm-dialog';
	import { InlineMessage } from '$lib/components/ui/inline-message';
	import { Skeleton } from '$lib/components/ui/skeleton';
	import { formatDateTime } from '$lib/utils';
	import UserDeletionProgress from '$lib/components/admin/UserDeletionProgress.svelte';
	import UserProjects from '$lib/components/admin/UserProjects.svelte';

	// One account, in full. The list answers "which account"; this answers
	// "what is this account, and what would closing it destroy".
	//
	// Its numbers come from the same assembly the table uses, so a figure here
	// and the row it was opened from cannot disagree.

	let { userId }: { userId: string } = $props();

	type Detail = {
		user: UserRow;
		oauth_providers: string[];
		projects_partial?: boolean;
	};

	let detail = $state<Detail | null>(null);
	let loaded = $state(false);
	let error = $state<string | null>(null);
	let busy = $state(false);
	let confirmOpen = $state(false);
	let operations = $state<string[]>([]);
	let copied = $state(false);

	const user = $derived(detail?.user ?? null);
	const isSelf = $derived(user?.id === authStore.user?.id);

	// The list's filters ride in the URL, so Back has to return to the view the
	// administrator actually left — not to an unfiltered page one.
	const backHref = $derived(`/admin${page.url.search}`);

	async function load() {
		const { data, error: err } = await api.GET('/api/v1/admin/users/{user_id}', {
			params: { path: { user_id: userId } }
		});
		loaded = true;
		if (err) {
			error = problemMessage(err, 'Could not load that account.');
			return;
		}
		detail = data as Detail;
		error = null;
	}

	$effect(() => {
		void load();
	});

	async function patch(body: Record<string, string>) {
		if (!user) return;
		error = null;
		busy = true;
		const { error: err } = await withRecentMfa(() =>
			api.PATCH('/api/v1/admin/users/{user_id}', {
				params: { path: { user_id: user.id } },
				body: body as never
			})
		);
		busy = false;
		if (err) {
			error = problemMessage(err, 'Could not update that account.');
			return;
		}
		await load();
	}

	async function confirmDelete() {
		if (!user) return;
		error = null;
		busy = true;
		const { data, error: err } = await withRecentMfa(() =>
			api.DELETE('/api/v1/admin/users/{user_id}', {
				params: { path: { user_id: user.id } },
				body: { confirm_email: user.email } as never
			})
		);
		busy = false;
		if (err || !data) {
			error = problemMessage(err, 'Could not start that deletion.');
			return;
		}
		operations = [...operations, data.operation_id];
		toast.success(`Deleting ${user.email}. This cannot be undone or cancelled.`);
		await load();
	}

	async function copyId() {
		if (!user) return;
		// Load-bearing, not a convenience: the audit log records `actor_id` and
		// `target_id` as opaque UUIDs and nothing else, so this is how a journald
		// line gets mapped back to a person.
		await navigator.clipboard.writeText(user.id);
		copied = true;
		setTimeout(() => (copied = false), 1500);
	}

	const authMethod = $derived(
		detail === null
			? ''
			: detail.oauth_providers.length === 0
				? 'Password'
				: `Password and ${detail.oauth_providers.join(', ')}`
	);

	const stats = $derived(
		user === null
			? []
			: [
					{
						label: 'Projects owned',
						value: user.usage.projects_owned === null ? '—' : String(user.usage.projects_owned)
					},
					{
						label: 'Workflow runs',
						value: user.usage.workflow_runs === null ? '—' : String(user.usage.workflow_runs),
						hint: 'Runs on projects that still exist. Deleting a project removes its run history.'
					},
					{ label: 'Last run', value: formatDateTime(user.usage.last_run_at) },
					{ label: 'Last sign-in', value: formatDateTime(user.last_login_at) }
				]
	);
</script>

<section class="space-y-6">
	<nav aria-label="Breadcrumb" class="text-muted-foreground text-sm">
		<a href={backHref} class="hover:text-foreground underline">Users</a>
		<span aria-hidden="true"> / </span>
		<span class="text-foreground">{user?.email ?? '…'}</span>
	</nav>

	{#if error}
		<InlineMessage
			variant="error"
			title={error}
			actionLabel="Try again"
			onAction={() => void load()}
		/>
	{/if}

	{#if !loaded}
		<Skeleton class="h-40 w-full" />
	{:else if user}
		{#each operations as operationId (operationId)}
			<UserDeletionProgress
				{operationId}
				onfinished={() => {
					operations = operations.filter((id) => id !== operationId);
					void goto(backHref);
				}}
			/>
		{/each}

		<div class="flex flex-wrap items-baseline gap-3">
			<h2 class="text-lg font-medium">{user.email}</h2>
			<span class="inline-block rounded-full border px-2 py-0.5 text-xs">
				{STATUS_LABELS[displayStatus(user)] ?? displayStatus(user)}
			</span>
			{#if user.role === 'admin' && !user.totp_confirmed}
				<span class="text-destructive text-xs">
					administrator without confirmed TOTP — every admin route refuses this account
				</span>
			{/if}
		</div>

		<div class="rounded-md border p-4">
			<h3 class="mb-3 text-sm font-medium">Identity</h3>
			<dl class="grid gap-x-6 gap-y-3 text-sm sm:grid-cols-2">
				<div>
					<dt class="text-muted-foreground text-xs">Display name</dt>
					<dd>{user.display_name ?? '—'}</dd>
				</div>
				<div>
					<dt class="text-muted-foreground text-xs">Email</dt>
					<dd>
						{user.email}
						{#if !user.email_verified}
							<span class="text-muted-foreground text-xs">(unverified)</span>
						{/if}
					</dd>
				</div>
				<div>
					<dt class="text-muted-foreground text-xs">Role</dt>
					<dd class="capitalize">{user.role}</dd>
				</div>
				<div>
					<dt class="text-muted-foreground text-xs">Sign-in method</dt>
					<dd>{authMethod}</dd>
				</div>
				<div>
					<dt class="text-muted-foreground text-xs">Two-factor</dt>
					<dd>{user.totp_confirmed ? 'Enrolled' : 'Not enrolled'}</dd>
				</div>
				<div>
					<dt class="text-muted-foreground text-xs">Joined</dt>
					<dd>{formatDateTime(user.created_at)}</dd>
				</div>
				<div class="sm:col-span-2">
					<dt class="text-muted-foreground text-xs">Account id</dt>
					<dd class="flex items-center gap-2">
						<code class="font-mono text-xs">{user.id}</code>
						<Button variant="ghost" size="sm" onclick={copyId}>
							{copied ? 'Copied' : 'Copy'}
						</Button>
					</dd>
				</div>
			</dl>
		</div>

		<div class="rounded-md border p-4">
			<h3 class="mb-3 text-sm font-medium">Usage</h3>
			{#if detail?.projects_partial}
				<p class="text-muted-foreground mb-3 text-xs">
					The database is busy, so project counts are unavailable.
				</p>
			{/if}
			<dl class="grid grid-cols-2 gap-4 lg:grid-cols-4">
				{#each stats as stat (stat.label)}
					<div title={stat.hint ?? ''}>
						<dt class="text-muted-foreground text-xs">{stat.label}</dt>
						<dd class="text-xl font-semibold tabular-nums">{stat.value}</dd>
					</div>
				{/each}
			</dl>
		</div>

		<div class="rounded-md border p-4">
			<h3 class="mb-3 text-sm font-medium">Projects</h3>
			<UserProjects userId={user.id} email={user.email} />
		</div>

		<div class="rounded-md border p-4">
			<h3 class="mb-3 text-sm font-medium">Access</h3>
			<div class="flex flex-wrap gap-2">
				<Button
					variant="outline"
					size="sm"
					disabled={busy || isSelf}
					onclick={() => patch({ status: user.status === 'active' ? 'disabled' : 'active' })}
				>
					{user.status === 'active' ? 'Disable account' : 'Enable account'}
				</Button>
				<Button
					variant="outline"
					size="sm"
					disabled={busy || isSelf}
					onclick={() => patch({ role: user.role === 'admin' ? 'member' : 'admin' })}
				>
					{user.role === 'admin' ? 'Demote to member' : 'Promote to administrator'}
				</Button>
			</div>
			<p class="text-muted-foreground mt-2 text-xs">
				Both are reversible. Disabling revokes every session immediately.
			</p>
		</div>

		<!-- Its own block, and last. Enable/disable and promote/demote can be undone;
			 this cannot, and once started it cannot even be cancelled. Sitting it
			 beside them invites the wrong click. -->
		<div class="border-destructive/40 rounded-md border p-4">
			<h3 class="text-destructive mb-1 text-sm font-medium">Danger zone</h3>
			<p class="text-muted-foreground mb-3 text-xs">
				Deleting removes the account, every project it owns, and all of their data and uploads. It
				cannot be undone or cancelled once it starts.
			</p>
			<Button
				variant="outline"
				size="sm"
				class="border-destructive/40 text-destructive"
				disabled={busy || isSelf}
				onclick={() => (confirmOpen = true)}
			>
				Delete this account
			</Button>
			{#if isSelf}
				<p class="text-muted-foreground mt-2 text-xs">
					You cannot delete your own account: it would revoke your session mid-operation and leave
					nobody able to resume it.
				</p>
			{/if}
		</div>
	{/if}
</section>

<ConfirmDialog
	bind:open={confirmOpen}
	title={`Delete ${user?.email ?? ''}?`}
	description="This permanently deletes the account, every project it owns, and all of their data and uploads. It cannot be undone, and once started it cannot be cancelled. Type the address to confirm."
	confirmLabel="Delete account"
	requireText={user?.email ?? ''}
	onconfirm={confirmDelete}
/>
