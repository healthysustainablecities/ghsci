<script lang="ts">
	import { toast } from 'svelte-sonner';
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { withRecentMfa } from '$lib/admin/recentMfa.svelte';
	import {
		COLUMNS,
		DEFAULT_ORDER,
		PER_PAGE_CHOICES,
		STATUS_LABELS,
		clampPage,
		displayStatus,
		matches,
		nextUrl,
		pageCount,
		readParams,
		sortRows,
		type UserRow,
		type UserSummary
	} from '$lib/admin/usersTable';
	import { api } from '$lib/api/client';
	import { problemMessage } from '$lib/api/submit';
	import { authStore } from '$lib/stores/auth.svelte';
	import { Button } from '$lib/components/ui/button';
	import { ConfirmDialog } from '$lib/components/ui/confirm-dialog';
	import { InlineMessage } from '$lib/components/ui/inline-message';
	import { Input } from '$lib/components/ui/input';
	import { Select } from '$lib/components/ui/select';
	import { Skeleton } from '$lib/components/ui/skeleton';
	import { formatBytes, formatDateTime } from '$lib/utils';
	import SortableHeader from '$lib/components/admin/SortableHeader.svelte';
	import UserDeletionProgress from '$lib/components/admin/UserDeletionProgress.svelte';
	import UserProjects from '$lib/components/admin/UserProjects.svelte';
	import UserSummaryCards from '$lib/components/admin/UserSummaryCards.svelte';

	// Users, and the four things an administrator does to them: enable/disable,
	// promote/demote, move their projects to somebody else, and close the account.
	//
	// Every guard here is a COURTESY. The server refuses a non-admin, the last
	// active administrator and self-deletion regardless of what this renders —
	// disabling a button is a nicer error message, not the enforcement.
	//
	// The whole table arrives in ONE response and is searched, sorted and paged
	// here. The server has no `q`/`sort`/`offset` because sorting on project
	// counts is not expressible in SQL: they live in a different database file
	// from the accounts. Filtering in the browser also means no request per
	// keystroke — each one would otherwise re-run a DuckDB scan that takes a
	// process-wide lock, several times a second, against any running analysis.

	let rows = $state<UserRow[]>([]);
	let summary = $state<UserSummary | null>(null);
	let projectsPartial = $state(false);
	let truncated = $state(false);
	let loaded = $state(false);
	let refreshing = $state(false);
	let error = $state<string | null>(null);
	let busy = $state<string | null>(null);
	let exporting = $state(false);

	// --- storage sweep -----------------------------------------------
	//
	// A byte count is NEVER rendered without its measurement time. The walk that
	// produces it takes minutes, so a figure can easily be weeks old, and an
	// undated number invites reading it as current.
	let sweep = $state<{
		running: boolean;
		accounts_done: number;
		accounts_total: number;
		error: string | null;
	} | null>(null);
	let sweepPoll: ReturnType<typeof setInterval> | null = null;

	const measuredAt = $derived(summary?.storage_measured_at ?? null);

	async function pollSweep() {
		const { data } = await api.GET('/api/v1/admin/users/usage/refresh', {});
		if (!data) return;
		const status = data as typeof sweep & { running: boolean };
		const wasRunning = sweep?.running ?? false;
		sweep = status;
		if (wasRunning && !status.running) {
			stopPolling();
			// The results land in one atomic swap at the end, so there is nothing
			// worth showing until it finishes.
			await load();
		}
	}

	function stopPolling() {
		if (sweepPoll !== null) {
			clearInterval(sweepPoll);
			sweepPoll = null;
		}
	}

	async function startSweep() {
		error = null;
		const { error: err } = await withRecentMfa(() =>
			api.POST('/api/v1/admin/users/usage/refresh', {})
		);
		if (err) {
			error = problemMessage(err, 'Could not start the storage measurement.');
			return;
		}
		sweep = { running: true, accounts_done: 0, accounts_total: 0, error: null };
		stopPolling();
		sweepPoll = setInterval(() => void pollSweep(), 2000);
	}

	$effect(() => stopPolling);

	//: Which row has its project list open. One at a time: the list is a query
	//: per user, and an administrator is looking at one account, not all of them.
	let expanded = $state<string | null>(null);

	// Closing an account has no undo, so it takes a typed confirmation of the
	// address: a row in a table is not something anybody can sanity-check.
	let confirmOpen = $state(false);
	let target = $state<UserRow | null>(null);
	// Deletions to follow. Finished ones are dropped after they report `done`.
	let operations = $state<string[]>([]);

	// --- URL-backed view state ---------------------------------------
	//
	// In the query string, not component state: bookmarkable, shareable in a
	// ticket, survives a reload, and survives Back from a user's detail page.
	const params = $derived(readParams(page.url));

	// The search box binds to LOCAL state and mirrors into the URL on a delay.
	// `goto` is an async navigation; binding the input straight to the URL
	// desyncs the field under fast typing and drops characters.
	let searchText = $state('');
	let searchInput = $state<HTMLInputElement | null>(null);
	$effect(() => {
		// One-way: adopt the URL only when it disagrees with what was typed, so
		// Back and a shared link populate the box without fighting the typist.
		if (params.q !== searchText.trim()) searchText = params.q;
	});
	$effect(() => {
		const typed = searchText;
		const timer = setTimeout(() => {
			if (typed.trim() !== params.q) void navigate({ q: typed.trim() });
		}, 250);
		return () => clearTimeout(timer);
	});

	function navigate(patch: Record<string, string | number>) {
		return goto(nextUrl(page.url, patch), {
			keepFocus: true,
			noScroll: true,
			replaceState: true
		});
	}

	function onsort(token: string) {
		const order = params.sort === token && params.order === 'asc' ? 'desc' : 'asc';
		void navigate({ sort: token, order });
	}

	// --- the derived table -------------------------------------------

	const filtered = $derived(
		sortRows(
			rows.filter((r) => matches(r, params)),
			params.sort,
			params.order
		)
	);
	const pages = $derived(pageCount(filtered.length, params.per));
	const currentPage = $derived(clampPage(params.page, filtered.length, params.per));
	const visible = $derived(
		filtered.slice((currentPage - 1) * params.per, currentPage * params.per)
	);
	const first = $derived(filtered.length === 0 ? 0 : (currentPage - 1) * params.per + 1);
	const last = $derived(Math.min(currentPage * params.per, filtered.length));
	const filtering = $derived(
		params.q !== '' || params.role !== 'all' || params.status !== 'all' || params.totp !== 'all'
	);

	// An active sort on a responsive-hidden column would otherwise look like an
	// arbitrary order with no visible control to change it.
	const sortColumn = $derived(COLUMNS.find((c) => c.token === params.sort));
	const sortHidden = $derived(Boolean(sortColumn?.responsive));

	// One live region, announcing the SETTLED result. Debounced because
	// `aria-live` queues: typing "ada" would otherwise enqueue three counts and
	// a screen reader would read all three.
	let announcement = $state('');
	$effect(() => {
		const text = loaded
			? `${filtered.length} of ${rows.length} users, showing ${first} to ${last}, sorted by ${sortColumn?.label ?? ''}, ${params.order === 'asc' ? 'ascending' : 'descending'}`
			: '';
		const timer = setTimeout(() => (announcement = text), 500);
		return () => clearTimeout(timer);
	});

	// --- loading -----------------------------------------------------

	export async function load() {
		refreshing = true;
		const { data, error: err } = await api.GET('/api/v1/admin/users', {});
		refreshing = false;
		if (err) {
			error = problemMessage(err, 'Could not load users.');
			loaded = true;
			return;
		}
		const body = data as {
			items: UserRow[];
			summary?: UserSummary;
			projects_partial?: boolean;
			truncated?: boolean;
			next_cursor?: string | null;
		};
		rows = body.items;
		summary = body.summary ?? null;
		projectsPartial = body.projects_partial ?? false;
		// A response that still carries a cursor, or carries no summary, came from
		// an older API than this bundle: it is ONE PAGE, so filtering and exporting
		// it would silently act on a subset. Treat it as truncated and say so.
		truncated = (body.truncated ?? false) || Boolean(body.next_cursor) || !body.summary;
		error = null;
		loaded = true;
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

	// --- export ------------------------------------------------------

	async function exportCsv() {
		// The ids currently shown, in the order shown, so "current sort order" on
		// the button means what it says. The server formats, escapes and audits;
		// it never re-derives the filter, so there is one implementation of it.
		exporting = true;
		const { data, error: err } = await withRecentMfa(() =>
			api.POST('/api/v1/admin/users/export', {
				body: { user_ids: filtered.map((row) => row.id) } as never,
				parseAs: 'blob'
			})
		);
		exporting = false;
		if (err || !data) {
			error = problemMessage(err, 'Could not export those users.');
			return;
		}
		const url = URL.createObjectURL(data as Blob);
		const anchor = document.createElement('a');
		anchor.href = url;
		anchor.download = 'ghsci-users.csv';
		anchor.click();
		URL.revokeObjectURL(url);
	}
</script>

<section class="space-y-4">
	<div class="flex items-baseline justify-between">
		<h2 class="text-lg font-medium">Users</h2>
		<span class="text-muted-foreground text-xs">
			{#if loaded}
				{filtering ? `${filtered.length} of ${rows.length} match` : `${rows.length} accounts`}
			{/if}
		</span>
	</div>

	<UserSummaryCards {summary} onfilter={(patch) => void navigate(patch)} />

	{#if summary && summary.admins_without_totp > 0}
		<!-- Not a statistic. `require_admin` refuses these accounts on every admin
		     route, so each row looks like a working administrator and is not one. -->
		<InlineMessage
			variant="warning"
			title={`${summary.admins_without_totp} administrator account${summary.admins_without_totp === 1 ? '' : 's'} cannot use the admin surface`}
			description="TOTP enrollment is unconfirmed, so every admin route refuses them."
			actionLabel="Show them"
			onAction={() => void navigate({ role: 'admin', totp: 'missing' })}
		/>
	{/if}

	{#if summary && summary.deletion_failed > 0}
		<!-- The account is frozen, its data is undeleted and an erasure request is
		     unfulfilled. The fix is one existing call, but only if somebody looks. -->
		<InlineMessage
			variant="warning"
			title={`${summary.deletion_failed} account deletion${summary.deletion_failed === 1 ? '' : 's'} stopped and needs attention`}
			description="The account is frozen and its data is undeleted until an administrator resumes the operation."
			actionLabel="Show them"
			onAction={() => void navigate({ status: 'deletion_failed' })}
		/>
	{/if}

	{#if truncated}
		<InlineMessage
			variant="warning"
			title="This list is incomplete"
			description="More accounts exist than the console loads at once, so the search, sort and export below cover only the accounts shown."
		/>
	{/if}

	{#if error}
		<InlineMessage
			variant="error"
			title={error}
			actionLabel="Try again"
			onAction={() => void load()}
		/>
	{/if}

	{#each operations as operationId (operationId)}
		<UserDeletionProgress {operationId} onfinished={() => finished(operationId)} />
	{/each}

	<!-- Toolbar. Kept OUTSIDE every {#if} below so the search field is never
	     unmounted mid-typing by a loading or empty branch. -->
	<div class="flex flex-wrap items-end gap-2">
		<div class="min-w-56 flex-1">
			<label class="text-muted-foreground text-xs" for="user-search">Search</label>
			<Input
				id="user-search"
				bind:ref={searchInput}
				bind:value={searchText}
				placeholder="Email, name or id"
				onkeydown={(event: KeyboardEvent) => {
					if (event.key === 'Escape') searchText = '';
				}}
			/>
		</div>
		<div>
			<label class="text-muted-foreground text-xs" for="user-role">Role</label>
			<Select
				id="user-role"
				value={params.role}
				onchange={(event) => void navigate({ role: event.currentTarget.value })}
			>
				<option value="all">All roles</option>
				<option value="admin">Administrators</option>
				<option value="member">Members</option>
			</Select>
		</div>
		<div>
			<label class="text-muted-foreground text-xs" for="user-status">Status</label>
			<Select
				id="user-status"
				value={params.status}
				onchange={(event) => void navigate({ status: event.currentTarget.value })}
			>
				<option value="all">All statuses</option>
				{#each Object.entries(STATUS_LABELS) as [value, label] (value)}
					<option {value}>{label}</option>
				{/each}
			</Select>
		</div>
		<Button
			variant="outline"
			size="sm"
			disabled={exporting || filtered.length === 0}
			onclick={exportCsv}
		>
			{exporting ? 'Exporting…' : `Export ${filtered.length} users`}
		</Button>
	</div>

	<div class="text-muted-foreground flex flex-wrap items-center gap-2 text-xs">
		<span>
			{#if sweep?.running}
				Measuring storage… {sweep.accounts_done} of {sweep.accounts_total} accounts
			{:else if measuredAt}
				Storage measured {formatDateTime(measuredAt)}
			{:else}
				Storage not measured yet
			{/if}
		</span>
		<!-- "all", because there is one deployment-wide sweep and no per-account
			 measure: a row-level "Measure" would lie about its scope. -->
		<Button variant="ghost" size="sm" disabled={sweep?.running} onclick={startSweep}>
			{measuredAt ? 'Refresh all' : 'Measure all'}
		</Button>
		{#if sweep?.error}
			<span class="text-destructive">{sweep.error}</span>
		{/if}
	</div>

	{#if sortHidden}
		<div class="text-muted-foreground flex items-center gap-2 text-xs">
			Sorted by {sortColumn?.label}
			<button
				class="underline"
				onclick={() => void navigate({ sort: 'joined', order: DEFAULT_ORDER })}
			>
				Clear sort
			</button>
		</div>
	{/if}

	{#if projectsPartial && !truncated}
		<InlineMessage
			variant="info"
			title="Project counts are unavailable"
			description="The database is busy, so accounts are shown without their project counts."
			actionLabel="Try again"
			onAction={() => void load()}
		/>
	{/if}

	<p class="sr-only" role="status" aria-live="polite">{announcement}</p>

	<!-- `tabindex="0"` so the right-hand columns are reachable when this scrolls.
	     A scroll container with no focusable child is a keyboard trap — axe's
	     `scrollable-region-focusable`, which both admin tables failed before this.
	     Svelte's rule does not model scrollable regions, so it reads the correct
	     fix as the violation; `role="region"` + `aria-label` is what makes the
	     focus stop announce itself rather than being a silent tab target. -->
	<!-- svelte-ignore a11y_no_noninteractive_tabindex -->
	<div
		class="overflow-x-auto rounded-md border"
		tabindex="0"
		role="region"
		aria-label="Users table"
	>
		<table class="w-full text-sm" aria-busy={refreshing && loaded}>
			<caption class="sr-only">
				Users{filtering ? ', filtered' : ''} — {filtered.length} of {rows.length} accounts
			</caption>
			<thead class="bg-muted text-muted-foreground">
				<tr>
					{#each COLUMNS as column (column.key)}
						{#if column.sortable}
							<SortableHeader
								label={column.label}
								token={column.token}
								active={params.sort === column.token}
								order={params.order}
								numeric={column.numeric}
								class={column.responsive ?? ''}
								{onsort}
							/>
						{:else}
							<th scope="col" class="px-3 py-2 text-right font-medium">{column.label}</th>
						{/if}
					{/each}
				</tr>
			</thead>
			<tbody class={refreshing && loaded ? 'opacity-60' : ''}>
				{#if !loaded}
					{#each [0, 1, 2, 3, 4] as index (index)}
						<tr class="border-t">
							{#each COLUMNS as column (column.key)}
								<td class="px-3 py-2 {column.responsive ?? ''}"><Skeleton class="h-4 w-full" /></td>
							{/each}
						</tr>
					{/each}
				{:else if visible.length === 0}
					<tr class="border-t">
						<td class="text-muted-foreground px-3 py-8 text-center" colspan={COLUMNS.length}>
							{#if filtering}
								No users match those filters.
								<button
									class="underline"
									onclick={() => void navigate({ q: '', role: 'all', status: 'all', totp: 'all' })}
								>
									Clear filters
								</button>
							{:else}
								No accounts yet. Invite someone from the Invitations section.
							{/if}
						</td>
					</tr>
				{:else}
					{#each visible as user (user.id)}
						{@const isSelf = user.id === authStore.user?.id}
						{@const state = displayStatus(user)}
						<tr class="border-t">
							<th scope="row" class="px-3 py-2 text-left font-normal">
								<!-- Carries the current query string so Back from the detail
									 page returns to THIS view, not to an unfiltered page one. -->
								<a class="hover:underline" href={`/admin/users/${user.id}${page.url.search}`}>
									{user.email}
								</a>
								{#if isSelf}
									<span class="text-muted-foreground ml-1 text-xs">(you)</span>
								{/if}
								{#if user.display_name}
									<div class="text-muted-foreground text-xs">{user.display_name}</div>
								{/if}
								{#if !user.email_verified}
									<div class="text-muted-foreground text-xs">unverified email</div>
								{/if}
							</th>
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
								<!-- A bordered pill, not muted text: `text-muted-foreground` is the
									 token for de-emphasised metadata everywhere else, which would
									 make the one status carrying a decision the least legible
									 thing in the row. -->
								<span
									class="inline-block rounded-full border px-2 py-0.5 text-xs {state === 'active'
										? ''
										: 'border-destructive/40 text-destructive'}"
								>
									{STATUS_LABELS[state] ?? state}
								</span>
							</td>
							<td class="px-3 py-2 text-right tabular-nums {COLUMNS[3].responsive}">
								{user.usage.projects_owned ?? '—'}
							</td>
							<td class="px-3 py-2 text-right tabular-nums {COLUMNS[4].responsive}">
								{user.usage.workflow_runs ?? '—'}
							</td>
							<td
								class="px-3 py-2 text-right tabular-nums {COLUMNS[5].responsive}"
								title={user.usage.storage_measured_at
									? `Measured ${formatDateTime(user.usage.storage_measured_at)}`
									: 'Not measured'}
							>
								<!-- Never `0 B` for an unmeasured account: it may hold gigabytes
									 nobody has walked yet, and a confident zero is a worse answer
									 than an absent one. -->
								{user.usage.storage_bytes === null ? '—' : formatBytes(user.usage.storage_bytes)}
							</td>
							<td class="text-muted-foreground px-3 py-2 {COLUMNS[6].responsive}">
								{formatDateTime(user.last_login_at)}
							</td>
							<td
								class="text-muted-foreground px-3 py-2 {COLUMNS[7].responsive}"
								title="Runs on projects that still exist. Deleting a project removes its run history."
							>
								{formatDateTime(user.usage.last_run_at)}
							</td>
							<td class="text-muted-foreground px-3 py-2 {COLUMNS[8].responsive}">
								{formatDateTime(user.created_at)}
							</td>
							<td class="px-3 py-2">
								<div class="flex justify-end gap-1">
									<Button
										variant="ghost"
										size="sm"
										class="text-muted-foreground"
										aria-expanded={expanded === user.id}
										aria-controls={`projects-${user.id}`}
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
										onclick={() =>
											patch(user, { role: user.role === 'admin' ? 'member' : 'admin' })}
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
								<td colspan={COLUMNS.length} class="px-3 py-3">
									<div id={`projects-${user.id}`} tabindex="-1">
										<UserProjects
											userId={user.id}
											email={user.email}
											candidates={rows.filter((u) => u.id !== user.id && u.status === 'active')}
										/>
									</div>
								</td>
							</tr>
						{/if}
					{/each}
				{/if}
			</tbody>
		</table>
	</div>

	{#if loaded && filtered.length > 0}
		<nav class="flex items-center justify-between gap-3 text-sm" aria-label="Pagination">
			<span class="text-muted-foreground text-xs">
				{first}–{last} of {filtered.length}
			</span>
			<div class="flex items-center gap-2">
				<label class="text-muted-foreground text-xs" for="user-per">Per page</label>
				<Select
					id="user-per"
					class="w-auto"
					value={String(params.per)}
					onchange={(event) => void navigate({ per: Number(event.currentTarget.value) })}
				>
					{#each PER_PAGE_CHOICES as choice (choice)}
						<option value={String(choice)}>{choice}</option>
					{/each}
				</Select>
				<Button
					variant="outline"
					size="sm"
					disabled={currentPage <= 1}
					onclick={() => void navigate({ page: currentPage - 1 })}
				>
					Previous
				</Button>
				<span class="text-muted-foreground text-xs">Page {currentPage} of {pages}</span>
				<Button
					variant="outline"
					size="sm"
					disabled={currentPage >= pages}
					onclick={() => void navigate({ page: currentPage + 1 })}
				>
					Next
				</Button>
			</div>
		</nav>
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
