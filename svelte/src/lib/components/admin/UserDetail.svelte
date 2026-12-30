<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { startUserDeletion, useAdminActions } from '#lib/admin/usersData.svelte.js';
	import { isUnenrolledAdmin } from '#lib/admin/usersTable.js';
	import { api } from '#lib/api/client.js';
	import type { components } from '#lib/api/schema.js';
	import { problemMessage, settled } from '#lib/api/submit.js';
	import UserDeletionProgress from '#lib/components/admin/UserDeletionProgress.svelte';
	import UserProjects from '#lib/components/admin/UserProjects.svelte';
	import UserRoleBadge from '#lib/components/admin/UserRoleBadge.svelte';
	import UserStatusBadge from '#lib/components/admin/UserStatusBadge.svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Card } from '#lib/components/ui/card/index.js';
	import { ConfirmDialog } from '#lib/components/ui/confirm-dialog/index.js';
	import { CopyButton } from '#lib/components/ui/copy-button/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { Skeleton } from '#lib/components/ui/skeleton/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { authStore } from '#lib/stores/auth.svelte.js';
	import { formatBytes, formatDateTime } from '#lib/utils.js';
	import {
		Ban,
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

	// One account, in full. The list answers "which account"; this answers "what
	// is this account, and what would closing it destroy".
	//
	// Its numbers come from the same assembly the table uses, so a figure here and
	// the row it was opened from cannot disagree — and it wears the same badges,
	// so an account does not change colour on the way here.

	let { userId }: { userId: string } = $props();

	let detail = $state.raw<components['schemas']['UserDetailOut'] | null>(null);
	let loadFailed = $state<string | null>(null);
	let error = $state<string | null>(null);
	let busy = $state(false);
	let confirmOpen = $state(false);
	let operations = $state<string[]>([]);

	const actions = useAdminActions();
	const user = $derived(detail?.user ?? null);
	const isSelf = $derived(user?.id === authStore.user?.id);

	// The list's filters ride in the URL, so Back has to return to the view the
	// administrator actually left — not to an unfiltered page one.
	const backHref = $derived(`/admin${page.url.search}`);

	async function load() {
		loadFailed = null;
		const { data, error: err } = await settled(
			api.GET('/api/v1/admin/users/{user_id}', { params: { path: { user_id: userId } } })
		);
		if (err || !data) loadFailed = problemMessage(err, m.admin_user_load_failed());
		else detail = data;
	}

	$effect(() => {
		void load();
	});

	/** This account differs now, here and in the users table. */
	async function changed() {
		await Promise.all([load(), actions.refresh()]);
	}

	async function patch(body: Record<string, string>) {
		if (!user) return;
		busy = true;
		error = await actions.patchUser(user.id, body);
		busy = false;
		if (!error) await load();
	}

	async function confirmDelete() {
		if (!user) return;
		error = null;
		busy = true;
		const started = await startUserDeletion(user);
		busy = false;
		if (started.error !== undefined) {
			error = started.error;
			return;
		}
		operations = [...operations, started.operationId];
		await changed();
	}

	const authMethod = $derived(
		detail === null
			? ''
			: detail.oauth_providers.length === 0
				? m.admin_user_password()
				: m.admin_user_password_and({ providers: detail.oauth_providers.join(', ') })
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
						label: m.admin_user_projects_owned(),
						value: String(user.usage.projects_owned ?? '—'),
						icon: FolderOpen,
						hint: ''
					},
					{
						label: m.admin_user_runs(),
						value: String(user.usage.workflow_runs ?? '—'),
						icon: Play,
						hint: m.admin_user_runs_hint()
					},
					{
						label: m.admin_storage(),
						// Never `0 B` for an unmeasured account: it may hold gigabytes nobody
						// has walked yet, and a confident zero is a worse answer than an
						// absent one.
						value: formatBytes(user.usage.storage_bytes),
						icon: HardDrive,
						hint: user.usage.storage_measured_at
							? m.admin_storage_measured_on({
									date: formatDateTime(user.usage.storage_measured_at)
								})
							: m.admin_storage_no_sweep()
					},
					{
						label: m.admin_user_last_sign_in(),
						value: formatDateTime(user.last_login_at),
						icon: LogIn,
						hint: ''
					}
				]
	);

	// What the total is made of, on the app's three status hues.
	const segments = $derived(
		detail?.storage == null
			? []
			: [
					{
						label: m.admin_user_uploads(),
						bytes: detail.storage.uploads_bytes,
						colour: 'var(--busy)'
					},
					{
						label: m.admin_user_project_data(),
						bytes: detail.storage.project_data_bytes,
						colour: 'var(--ok)'
					},
					{
						label: m.admin_user_artifacts(),
						bytes: detail.storage.artifacts_bytes,
						colour: 'var(--attention)'
					}
				]
	);

	// Guarded so a freshly measured, entirely empty account divides by its own
	// zero and renders three NaN-wide bars.
	const totalBytes = $derived(Math.max(detail?.storage?.total_bytes ?? 0, 1));

	const identity = $derived(
		user === null
			? []
			: [
					{ term: m.admin_user_display_name(), value: user.display_name ?? '—' },
					{
						term: m.admin_email(),
						value: user.email_verified
							? user.email
							: m.admin_user_email_unverified({ email: user.email })
					},
					{ term: m.admin_user_sign_in_method(), value: authMethod },
					{
						term: m.admin_user_two_factor(),
						value: user.totp_confirmed ? m.admin_user_enrolled() : m.admin_user_not_enrolled()
					},
					{ term: m.admin_user_joined(), value: formatDateTime(user.created_at) },
					{ term: m.admin_user_last_run(), value: formatDateTime(user.usage.last_run_at) }
				]
	);
</script>

<section class="space-y-6">
	<nav aria-label={m.settings_breadcrumb_label()}>
		<a
			href={backHref}
			class="text-muted-foreground hover:text-foreground inline-flex items-center gap-1 text-sm"
		>
			<ChevronLeft class="size-4" aria-hidden="true" />
			{m.admin_users()}
		</a>
	</nav>

	{#if loadFailed}
		<InlineMessage
			variant="error"
			title={loadFailed}
			actionLabel={m.try_again()}
			onAction={() => void load()}
		/>
	{/if}
	{#if error}
		<InlineMessage variant="error" title={error} />
	{/if}

	{#if user}
		{#each operations as operationId (operationId)}
			<UserDeletionProgress
				{operationId}
				onfinished={() => {
					operations = operations.filter((id) => id !== operationId);
					void actions.refresh();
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
						{m.admin_user_disable()}
					{:else}
						<Power aria-hidden="true" />
						{m.admin_user_enable()}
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
						{m.admin_user_demote()}
					{:else}
						<ShieldPlus aria-hidden="true" />
						{m.admin_user_promote()}
					{/if}
				</Button>
			</div>
		</header>

		{#if isUnenrolledAdmin(user)}
			<InlineMessage
				variant="error"
				title={m.admin_user_no_totp()}
				description={m.admin_user_no_totp_description()}
			/>
		{/if}

		{#if detail?.projects_partial}
			<InlineMessage
				variant="info"
				title={m.admin_users_counts_unavailable()}
				description={m.admin_user_count_unavailable_description()}
				actionLabel={m.try_again()}
				onAction={() => void load()}
			/>
		{/if}

		<dl class="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
			{#each stats as stat (stat.label)}
				{const Icon = $derived(stat.icon)}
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
			<Card>
				<h3 class="text-muted-foreground text-2xs font-semibold tracking-wide uppercase">
					{m.admin_user_identity()}
				</h3>
				<dl class="grid grid-cols-[auto_1fr] gap-x-6 gap-y-2 text-sm">
					{#each identity as item (item.term)}
						<dt class="text-muted-foreground">{item.term}</dt>
						<dd class="break-all">{item.value}</dd>
					{/each}
					<dt class="text-muted-foreground">{m.admin_user_id()}</dt>
					<dd class="flex items-center gap-1.5">
						<code class="font-mono text-xs break-all">{user.id}</code>
						<CopyButton
							variant="ghost"
							size="xs"
							class="text-muted-foreground shrink-0"
							aria-label={m.admin_user_copy_id()}
							text={user.id}
						>
							<Copy aria-hidden="true" />
							{m.tokens_copy()}
						</CopyButton>
					</dd>
				</dl>
			</Card>

			<Card>
				<h3 class="text-muted-foreground text-2xs font-semibold tracking-wide uppercase">
					{m.admin_storage()}
				</h3>
				{#if detail?.storage}
					<p class="mb-1 text-xl font-semibold tabular-nums">
						{formatBytes(detail.storage.total_bytes)}
					</p>
					<p class="text-muted-foreground mb-3 text-xs">
						{m.admin_storage_measured_on({ date: formatDateTime(detail.storage.measured_at) })}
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
						{m.admin_storage_unmeasured({ action: m.admin_storage_measure_all() })}
					</p>
				{/if}
			</Card>
		</div>

		<Card>
			<h3 class="text-muted-foreground text-2xs font-semibold tracking-wide uppercase">
				{user.usage.projects_owned === null
					? m.admin_projects()
					: m.admin_user_projects_count({ count: user.usage.projects_owned })}
			</h3>
			<UserProjects userId={user.id} ontransferred={() => void changed()} />
		</Card>

		<!-- Its own block, and last: the actions in the header can be undone, this
			 cannot. It says what it does, THEN offers to do it. -->
		<Card class="border-destructive/40">
			<div class="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between sm:gap-6">
				<div class="space-y-1">
					<h3 class="text-sm font-medium">{m.admin_user_delete_title()}</h3>
					{#if isSelf}
						<p class="text-muted-foreground text-xs">
							{m.admin_user_delete_self()}
						</p>
					{:else}
						<p class="text-muted-foreground text-xs">
							{m.admin_user_delete_description()}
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
					{m.admin_user_delete()}
				</Button>
			</div>
		</Card>
	{:else if !loadFailed}
		<div class="space-y-4">
			<Skeleton class="h-9 w-72" />
			<div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
				{#each [0, 1, 2, 3] as index (index)}
					<Skeleton class="h-20 w-full" />
				{/each}
			</div>
			<Skeleton class="h-48 w-full" />
		</div>
	{/if}
</section>

<ConfirmDialog
	bind:open={confirmOpen}
	title={m.admin_user_delete_confirm_title({ email: user?.email ?? '' })}
	description={m.admin_user_delete_warning()}
	confirmLabel={m.admin_user_delete()}
	requireText={user?.email ?? ''}
	onconfirm={confirmDelete}
/>
