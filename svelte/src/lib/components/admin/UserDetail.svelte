<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { withRecentMfa } from '#lib/admin/recentMfa.svelte.js';
	import { type UserRow } from '#lib/admin/usersTable.js';
	import { api } from '#lib/api/client.js';
	import { problemMessage } from '#lib/api/submit.js';
	import UserDeletionProgress from '#lib/components/admin/UserDeletionProgress.svelte';
	import UserProjects from '#lib/components/admin/UserProjects.svelte';
	import UserRoleBadge from '#lib/components/admin/UserRoleBadge.svelte';
	import UserStatusBadge from '#lib/components/admin/UserStatusBadge.svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { ConfirmDialog } from '#lib/components/ui/confirm-dialog/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { Skeleton } from '#lib/components/ui/skeleton/index.js';
	import { authStore } from '#lib/stores/auth.svelte.js';
	import { formatBytes, formatDateTime } from '#lib/utils.js';
	import {
		Ban,
		Check,
		ChevronLeft,
		Copy,
		FolderOpen,
		HardDrive,
		LogIn,
		Play,
		Power,
		ShieldMinus,
		ShieldPlus,
		Trash2
	} from '@lucide/svelte';
	import type { Component } from 'svelte';
	import { toast } from 'svelte-sonner';

	// One account, in full. The list answers "which account"; this answers "what
	// is this account, and what would closing it destroy".
	//
	// Its numbers come from the same assembly the table uses, so a figure here and
	// the row it was opened from cannot disagree — and it wears the same badges,
	// so an account does not change colour on the way here.

	let { userId }: { userId: string } = $props();

	type StorageBreakdown = {
		total_bytes: number;
		uploads_bytes: number;
		project_data_bytes: number;
		artifacts_bytes: number;
		measured_at: string;
	};

	type Detail = {
		user: UserRow;
		oauth_providers: string[];
		projects_partial?: boolean;
		storage?: StorageBreakdown | null;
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
				body: body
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
				body: { confirm_email: user.email }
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

	type Stat = { label: string; value: string; icon: Component; hint: string };

	// The same four figures the table carries, in the same card language as the
	// console's summary tiles — so the page reads as the row it was opened from,
	// enlarged, rather than as a second design.
	const stats = $derived<Stat[]>(
		user === null
			? []
			: [
					{
						label: 'Projects owned',
						value: user.usage.projects_owned === null ? '—' : String(user.usage.projects_owned),
						icon: FolderOpen,
						hint: ''
					},
					{
						label: 'Workflow runs',
						value: user.usage.workflow_runs === null ? '—' : String(user.usage.workflow_runs),
						icon: Play,
						hint: 'Runs on projects that still exist. Deleting a project removes its run history.'
					},
					{
						label: 'Storage',
						// Never `0 B` for an unmeasured account: it may hold gigabytes nobody
						// has walked yet, and a confident zero is a worse answer than an
						// absent one.
						value: user.usage.storage_bytes == null ? '—' : formatBytes(user.usage.storage_bytes),
						icon: HardDrive,
						hint: user.usage.storage_measured_at
							? `Measured ${formatDateTime(user.usage.storage_measured_at)}`
							: 'No sweep has measured this account yet.'
					},
					{
						label: 'Last sign-in',
						value: formatDateTime(user.last_login_at),
						icon: LogIn,
						hint: ''
					}
				]
	);

	// Uploads / project data / artifacts, on the app's three status hues. The
	// endpoint has returned this since PR3 and the page was dropping it, so an
	// administrator asking "what is this account holding" got one total and no
	// way to see what it was made of.
	const segments = $derived(
		detail?.storage == null
			? []
			: [
					{ label: 'Uploads', bytes: detail.storage.uploads_bytes, colour: 'var(--busy)' },
					{
						label: 'Project data',
						bytes: detail.storage.project_data_bytes,
						colour: 'var(--ok)'
					},
					{ label: 'Artifacts', bytes: detail.storage.artifacts_bytes, colour: 'var(--attention)' }
				]
	);

	// Guarded so a freshly measured, entirely empty account divides by its own
	// zero and renders three NaN-wide bars.
	const totalBytes = $derived(Math.max(detail?.storage?.total_bytes ?? 0, 1));

	const identity = $derived(
		user === null
			? []
			: [
					{ term: 'Display name', value: user.display_name ?? '—' },
					{
						term: 'Email',
						value: user.email_verified ? user.email : `${user.email} (unverified)`
					},
					{ term: 'Sign-in method', value: authMethod },
					{ term: 'Two-factor', value: user.totp_confirmed ? 'Enrolled' : 'Not enrolled' },
					{ term: 'Joined', value: formatDateTime(user.created_at) },
					{ term: 'Last run', value: formatDateTime(user.usage.last_run_at) }
				]
	);
</script>

<section class="space-y-6">
	<!-- A back link, not a two-crumb breadcrumb: there is exactly one place this
		 page is reached from, and "Users / ada@example.org" spent a line repeating
		 the heading directly beneath it. -->
	<nav aria-label="Breadcrumb">
		<a
			href={backHref}
			class="text-muted-foreground hover:text-foreground inline-flex items-center gap-1 text-sm"
		>
			<ChevronLeft class="size-4" aria-hidden="true" />
			Users
		</a>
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
		<div class="space-y-4">
			<Skeleton class="h-9 w-72" />
			<div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
				{#each [0, 1, 2, 3] as index (index)}
					<Skeleton class="h-20 w-full" />
				{/each}
			</div>
			<Skeleton class="h-48 w-full" />
		</div>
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

		<!-- Identity on the left, the two REVERSIBLE actions on the right. Deleting
			 is not among them — it lives in its own block at the foot of the page. -->
		<header class="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
			<div class="min-w-0">
				<h2 class="text-xl font-semibold break-all">{user.email}</h2>
				<div class="mt-1.5 flex flex-wrap items-center gap-1.5">
					<UserStatusBadge {user} />
					<UserRoleBadge {user} />
					{#if user.display_name}
						<span class="text-muted-foreground text-sm">{user.display_name}</span>
					{/if}
				</div>
			</div>
			<div class="flex shrink-0 flex-wrap gap-2">
				<Button
					variant="outline"
					size="sm"
					disabled={busy || isSelf}
					onclick={() => patch({ status: user.status === 'active' ? 'disabled' : 'active' })}
				>
					{#if user.status === 'active'}
						<Ban aria-hidden="true" />
						Disable account
					{:else}
						<Power aria-hidden="true" />
						Enable account
					{/if}
				</Button>
				<Button
					variant="outline"
					size="sm"
					disabled={busy || isSelf}
					onclick={() => patch({ role: user.role === 'admin' ? 'member' : 'admin' })}
				>
					{#if user.role === 'admin'}
						<ShieldMinus aria-hidden="true" />
						Demote to member
					{:else}
						<ShieldPlus aria-hidden="true" />
						Promote to administrator
					{/if}
				</Button>
			</div>
		</header>

		{#if user.role === 'admin' && !user.totp_confirmed}
			<InlineMessage
				variant="error"
				title="This administrator cannot use the admin surface"
				description="TOTP enrollment is unconfirmed, so every admin route refuses this account until it is enrolled."
			/>
		{/if}

		{#if detail?.projects_partial}
			<InlineMessage
				variant="info"
				title="Project counts are unavailable"
				description="The database is busy, so this account is shown without its project count."
				actionLabel="Try again"
				onAction={() => void load()}
			/>
		{/if}

		<dl class="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
			{#each stats as stat (stat.label)}
				{@const Icon = stat.icon}
				<div class="bg-card rounded-lg border px-3 py-2.5" title={stat.hint}>
					<dt class="text-muted-foreground flex items-center gap-1.5 text-xs font-medium">
						<Icon class="size-3.5" aria-hidden="true" />
						{stat.label}
					</dt>
					<dd class="mt-0.5 text-xl font-semibold tabular-nums">{stat.value}</dd>
				</div>
			{/each}
		</dl>

		<div class="grid gap-4 lg:grid-cols-2">
			<div class="rounded-lg border p-4">
				<h3 class="text-muted-foreground mb-3 text-[11px] font-semibold tracking-wide uppercase">
					Identity
				</h3>
				<dl class="grid grid-cols-[auto_1fr] gap-x-6 gap-y-2 text-sm">
					{#each identity as item (item.term)}
						<dt class="text-muted-foreground">{item.term}</dt>
						<dd class="break-all">{item.value}</dd>
					{/each}
					<dt class="text-muted-foreground">Account id</dt>
					<dd class="flex items-center gap-1.5">
						<code class="font-mono text-xs break-all">{user.id}</code>
						<Button
							variant="ghost"
							size="icon-xs"
							class="text-muted-foreground shrink-0"
							title="Copy account id"
							onclick={copyId}
						>
							{#if copied}
								<Check class="text-ok-foreground" aria-hidden="true" />
							{:else}
								<Copy aria-hidden="true" />
							{/if}
							<span class="sr-only">{copied ? 'Account id copied' : 'Copy account id'}</span>
						</Button>
					</dd>
				</dl>
			</div>

			<div class="rounded-lg border p-4">
				<h3 class="text-muted-foreground mb-3 text-[11px] font-semibold tracking-wide uppercase">
					Storage
				</h3>
				{#if detail?.storage}
					<p class="mb-1 text-xl font-semibold tabular-nums">
						{formatBytes(detail.storage.total_bytes)}
					</p>
					<p class="text-muted-foreground mb-3 text-xs">
						Measured {formatDateTime(detail.storage.measured_at)}
					</p>
					<!-- Decorative: every segment is named with its size in the list
						 below, so the bar adds proportion, not information. -->
					<div class="bg-muted mb-2 flex h-2 overflow-hidden rounded-full" aria-hidden="true">
						{#each segments as segment (segment.label)}
							<span
								style="width: {(segment.bytes / totalBytes) * 100}%; background: {segment.colour}"
							></span>
						{/each}
					</div>
					<dl class="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
						{#each segments as segment (segment.label)}
							<dt class="text-muted-foreground flex items-center gap-1.5">
								<span
									class="size-2 shrink-0 rounded-[2px]"
									style="background: {segment.colour}"
									aria-hidden="true"
								></span>
								{segment.label}
							</dt>
							<dd class="tabular-nums">{formatBytes(segment.bytes)}</dd>
						{/each}
					</dl>
				{:else}
					<p class="text-muted-foreground text-sm">
						Not measured. Run <span class="text-foreground">Measure all</span> from the users list to
						walk every account's files.
					</p>
				{/if}
			</div>
		</div>

		<div class="rounded-lg border p-4">
			<h3 class="text-muted-foreground mb-3 text-[11px] font-semibold tracking-wide uppercase">
				Projects{user.usage.projects_owned === null ? '' : ` (${user.usage.projects_owned})`}
			</h3>
			<UserProjects userId={user.id} />
		</div>

		<!-- Its own block, and last. Enable/disable and promote/demote can be undone;
			 this cannot, and once started it cannot even be cancelled. Sitting it
			 beside them in the header invites the wrong click. -->
		<!-- Says what it does, THEN offers to do it. The button used to sit above its
			 own description, so the box asked for a click before it explained the
			 consequence — and with no heading of its own, a destructive button was
			 acting as the title. Explanation left, action right: the reading order is
			 the safe order, and the control is out of the path of the eye. -->
		<div class="border-destructive/40 rounded-lg border p-4">
			<div class="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between sm:gap-6">
				<div class="space-y-1">
					<h3 class="text-sm font-medium">Delete this account</h3>
					<!-- One reason or the other, never both. On your own account the
						 action is unavailable, so what it WOULD have removed is beside the
						 point — the only thing worth saying is why the button is dead. -->
					{#if isSelf}
						<p class="text-muted-foreground text-xs">
							You cannot delete your own account: it would revoke your session mid-operation and
							leave nobody able to resume it.
						</p>
					{:else}
						<p class="text-muted-foreground text-xs">
							Removes the account, every project it owns, and all of their data and uploads. It
							cannot be undone or cancelled once it starts.
						</p>
					{/if}
				</div>
				<Button
					variant="destructive"
					size="sm"
					class="shrink-0 self-start sm:self-auto"
					disabled={busy || isSelf}
					onclick={() => (confirmOpen = true)}
				>
					<Trash2 aria-hidden="true" />
					Delete account
				</Button>
			</div>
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
