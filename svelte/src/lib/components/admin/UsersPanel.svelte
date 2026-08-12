<script lang="ts">
	import { toast } from 'svelte-sonner';
	import {
		Ban,
		ChevronRight,
		Ellipsis,
		HardDrive,
		LoaderCircle,
		MailWarning,
		Power,
		ShieldAlert,
		ShieldCheck,
		ShieldMinus,
		ShieldPlus,
		Trash2,
		TriangleAlert,
		User,
		X
	} from '@lucide/svelte';
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { withRecentMfa } from '$lib/admin/recentMfa.svelte';
	import {
		COLUMNS,
		DEFAULT_ORDER,
		PER_PAGE_CHOICES,
		RESPONSIVE,
		SORT_LABELS,
		STATUS_LABELS,
		roleLabel,
		roleTitle,
		clampPage,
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
	import { Badge } from '$lib/components/ui/badge';
	import { Button } from '$lib/components/ui/button';
	import {
		DropdownMenu,
		DropdownMenuContent,
		DropdownMenuItem,
		DropdownMenuTrigger
	} from '$lib/components/ui/dropdown-menu';
	import { ConfirmDialog } from '$lib/components/ui/confirm-dialog';
	import { InlineMessage } from '$lib/components/ui/inline-message';
	import { Input } from '$lib/components/ui/input';
	import { Select } from '$lib/components/ui/select';
	import { Skeleton } from '$lib/components/ui/skeleton';
	import { formatBytes, formatDate, formatDateTime, formatTime } from '$lib/utils';
	import SortableHeader from '$lib/components/admin/SortableHeader.svelte';
	import UserDeletionProgress from '$lib/components/admin/UserDeletionProgress.svelte';
	import UserRowDetail from '$lib/components/admin/UserRowDetail.svelte';
	import UserStatusBadge from '$lib/components/admin/UserStatusBadge.svelte';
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

	// The filter bar's dropdowns. `all` is prepended rather than stored in the
	// vocabularies, which describe a user's actual state — no user is ever "all".
	const ROLE_FILTERS = [
		{ value: 'all', label: 'All roles' },
		{ value: 'admin', label: 'Administrators' },
		{ value: 'member', label: 'Members' }
	];
	const STATUS_FILTERS = [
		{ value: 'all', label: 'All statuses' },
		...Object.entries(STATUS_LABELS).map(([value, label]) => ({ value, label }))
	];
	const PER_PAGE_OPTIONS = PER_PAGE_CHOICES.map((choice) => ({
		value: String(choice),
		label: String(choice)
	}));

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
			? `${filtered.length} of ${rows.length} users, showing ${first} to ${last}, sorted by ${SORT_LABELS[params.sort] ?? ''}, ${params.order === 'asc' ? 'ascending' : 'descending'}`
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

<!-- `@container`: the column thresholds in COLUMNS are measured against THIS
	 box, not the window. Declared here rather than in the route layout so the
	 panel carries its own query context and behaves the same wherever it is
	 mounted — including in the component tests, which render it directly. -->
<section class="@container space-y-4">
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
				options={ROLE_FILTERS}
				onvalue={(role) => void navigate({ role })}
			/>
		</div>
		<div>
			<label class="text-muted-foreground text-xs" for="user-status">Status</label>
			<Select
				id="user-status"
				value={params.status}
				options={STATUS_FILTERS}
				onvalue={(status) => void navigate({ status })}
			/>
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

	<!-- One status strip rather than two stacked rows: the sweep readout and the
	     hidden-column sort notice are both ambient metadata about the table below,
	     and each on its own line pushed the table another 20px down the page. -->
	<div class="text-muted-foreground flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
		<span class="inline-flex items-center gap-1.5">
			{#if sweep?.running}
				<LoaderCircle class="text-busy-foreground size-3.5 animate-spin" aria-hidden="true" />
				Measuring storage… {sweep.accounts_done} of {sweep.accounts_total} accounts
			{:else if measuredAt}
				<HardDrive class="size-3.5" aria-hidden="true" />
				Storage measured {formatDateTime(measuredAt)}
			{:else}
				<HardDrive class="size-3.5" aria-hidden="true" />
				Storage not measured yet
			{/if}
		</span>
		<!-- "all", because there is one deployment-wide sweep and no per-account
			 measure: a row-level "Measure" would lie about its scope. -->
		<Button variant="ghost" size="xs" disabled={sweep?.running} onclick={startSweep}>
			{measuredAt ? 'Refresh all' : 'Measure all'}
		</Button>
		{#if sweep?.error}
			<span class="text-destructive inline-flex items-center gap-1.5">
				<TriangleAlert class="size-3.5" aria-hidden="true" />
				{sweep.error}
			</span>
		{/if}

		{#if sortHidden}
			<!-- The sorted column is off-screen at this width, so the order would
			     otherwise look arbitrary with no visible control to change it. -->
			<Badge variant="secondary" class="ms-auto gap-1.5 py-1">
				Sorted by {SORT_LABELS[params.sort]}
				<button
					type="button"
					class="hover:text-accent-foreground -me-0.5 rounded-sm"
					aria-label="Clear sort"
					onclick={() => void navigate({ sort: 'joined', order: DEFAULT_ORDER })}
				>
					<X class="size-3" aria-hidden="true" />
				</button>
			</Badge>
		{/if}
	</div>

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
		class="overflow-x-auto rounded-lg border"
		tabindex="0"
		role="region"
		aria-label="Users table"
	>
		<table class="w-full text-sm" aria-busy={refreshing && loaded}>
			<caption class="sr-only">
				Users{filtering ? ', filtered' : ''} — {filtered.length} of {rows.length} accounts
			</caption>
			<thead class="bg-muted/50 text-muted-foreground border-b">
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
							<!-- `sr-only` label, not an empty header: a column header with no
							     accessible name leaves every cell under it unlabelled. -->
							<th
								scope="col"
								class="px-2.5 py-2 text-right text-[11px] font-semibold tracking-wide uppercase"
							>
								<span class={column.key === 'expand' ? 'sr-only' : ''}>{column.label}</span>
							</th>
						{/if}
					{/each}
				</tr>
			</thead>
			<tbody class={refreshing && loaded ? 'opacity-60' : ''}>
				{#if !loaded}
					{#each [0, 1, 2, 3, 4] as index (index)}
						<tr class="border-t">
							{#each COLUMNS as column (column.key)}
								<td class="px-2.5 py-2.5 {column.responsive ?? ''}">
									<Skeleton class="h-4 w-full" />
								</td>
							{/each}
						</tr>
					{/each}
				{:else if visible.length === 0}
					<tr class="border-t">
						<td class="text-muted-foreground px-3 py-10 text-center" colspan={COLUMNS.length}>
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
						{@const isAdmin = user.role === 'admin'}
						{@const unenrolled = isAdmin && !user.totp_confirmed}
						<tr class="hover:bg-accent border-t transition-colors">
							<!-- A disclosure, not an action: it reveals a row in place, so it
								 stays visible with its `aria-expanded`/`aria-controls` pair
								 rather than hiding inside the actions menu — and it sits in
								 front of the row it opens. `w-px` keeps the column at the width
								 of its control instead of taking a share of the table. -->
							<td class="w-px py-2 pr-1 pl-2">
								<!-- Never disabled. It no longer reveals only projects: an account
									 that owns nothing still has activity, storage and identity to
									 show, so there is no state in which there is nothing behind it. -->
								<Button
									variant="ghost"
									size="icon-sm"
									class="text-muted-foreground"
									aria-expanded={expanded === user.id}
									aria-controls={`detail-${user.id}`}
									title="Show details"
									onclick={() => (expanded = expanded === user.id ? null : user.id)}
								>
									<ChevronRight
										class="transition-transform {expanded === user.id ? 'rotate-90' : ''}"
										aria-hidden="true"
									/>
									<span class="sr-only">Details</span>
								</Button>
							</td>
							<th scope="row" class="px-2.5 py-2 text-left font-normal">
								<div class="flex items-center gap-1.5">
									<!-- Carries the current query string so Back from the detail
										 page returns to THIS view, not to an unfiltered page one. -->
									<a
										class="hover:text-primary max-w-[22ch] truncate hover:underline"
										href={`/admin/users/${user.id}${page.url.search}`}
										title={user.email}
									>
										{user.email}
									</a>
									{#if !user.email_verified}
										<!-- An icon rather than a third line of text: it applies to
											 a minority of rows, and a line every row has to reserve
											 space for is what made this table three lines tall. -->
										<MailWarning
											class="text-attention-foreground size-3.5 shrink-0"
											aria-hidden="true"
										/>
										<span class="sr-only">unverified email</span>
									{/if}
									{#if isSelf}
										<span class="text-muted-foreground shrink-0 text-xs">(you)</span>
									{/if}
								</div>
								{#if user.display_name}
									<div class="text-muted-foreground max-w-[24ch] truncate text-xs">
										{user.display_name}
									</div>
								{/if}
							</th>
							<!-- Icon alone. Two roles, one of which is on nearly every row, so
								 the word was a column's worth of width spent restating the
								 shield. The name still reaches assistive tech (`sr-only`) and a
								 pointer (`title`) — the icon is the only thing that got shorter.
								 The header above it still reads "Role". -->
							<td class="w-px px-2.5 py-2 whitespace-nowrap">
								<!-- The `title` sits on the WRAPPER, not the icon: `title` as an
									 attribute of an <svg> is not a tooltip — SVG wants a <title>
									 child — so on the lucide component it would render and do
									 nothing. -->
								<span class="inline-flex" title={roleTitle(user)}>
									{#if unenrolled}
										<!-- Not decoration. An administrator without confirmed TOTP is
											 refused by `require_admin` on every admin route, so this row
											 looks like a working administrator and is not one. -->
										<ShieldAlert class="text-destructive size-4" aria-hidden="true" />
									{:else if isAdmin}
										<ShieldCheck class="size-4" aria-hidden="true" />
									{:else}
										<User class="text-muted-foreground size-4" aria-hidden="true" />
									{/if}
									<span class="sr-only">{roleLabel(user)}</span>
								</span>
							</td>
							<td class="px-2.5 py-2 whitespace-nowrap">
								<!-- A badge on a semantic token, not muted text:
									 `text-muted-foreground` marks de-emphasised metadata
									 everywhere else, which would make the one value carrying a
									 decision the least legible thing in the row. -->
								<UserStatusBadge {user} />
							</td>
							<td class="px-2.5 py-2 text-right tabular-nums {RESPONSIVE.projects}">
								{user.usage.projects_owned ?? '—'}
							</td>
							<td
								class="px-2.5 py-2 text-right whitespace-nowrap tabular-nums {RESPONSIVE.storage}"
								title={user.usage.storage_measured_at
									? `Measured ${formatDateTime(user.usage.storage_measured_at)}`
									: 'Not measured'}
							>
								<!-- Never `0 B` for an unmeasured account: it may hold gigabytes
									 nobody has walked yet, and a confident zero is a worse answer
									 than an absent one. -->
								{user.usage.storage_bytes === null ? '—' : formatBytes(user.usage.storage_bytes)}
							</td>
							<!-- Date over time, not "9 Aug 2026, 14:32" on one line: the column
								 becomes as narrow as its date, and the second line costs nothing
								 because the account cell already makes the row two lines tall. -->
							<td
								class="text-muted-foreground px-2.5 py-2 whitespace-nowrap {RESPONSIVE.last_login}"
								title={formatDateTime(user.last_login_at)}
							>
								<span class="flex flex-col leading-tight">
									<span>{formatDate(user.last_login_at)}</span>
									{#if user.last_login_at}
										<span class="text-[11px] opacity-80">{formatTime(user.last_login_at)}</span>
									{/if}
								</span>
							</td>
							<!-- `w-px`, like the disclosure: the actions column takes the width
								 of its control, and the slack goes to Account, which is the column
								 that actually has something long to show. -->
							<td class="w-px py-2 pr-2 pl-1">
								<div class="flex justify-end gap-0.5">
									<!-- The three mutations behind one menu. Four side-by-side text
										 buttons were ~340px of the row's width — they squeezed every
										 other column until it wrapped, which is the whole reason the
										 table was unreadable. -->
									<DropdownMenu>
										<DropdownMenuTrigger
											class="text-muted-foreground"
											aria-label={`Actions for ${user.email}`}
										>
											<Ellipsis aria-hidden="true" />
										</DropdownMenuTrigger>
										<DropdownMenuContent>
											<DropdownMenuItem
												disabled={busy === user.id || isSelf}
												onSelect={() =>
													patch(user, { status: user.status === 'active' ? 'disabled' : 'active' })}
											>
												{#if user.status === 'active'}
													<Ban aria-hidden="true" />
													Disable
												{:else}
													<Power aria-hidden="true" />
													Enable
												{/if}
											</DropdownMenuItem>
											<DropdownMenuItem
												disabled={busy === user.id || isSelf}
												onSelect={() => patch(user, { role: isAdmin ? 'member' : 'admin' })}
											>
												{#if isAdmin}
													<ShieldMinus aria-hidden="true" />
													Demote
												{:else}
													<ShieldPlus aria-hidden="true" />
													Promote
												{/if}
											</DropdownMenuItem>
											<DropdownMenuItem
												variant="destructive"
												disabled={busy === user.id || isSelf}
												onSelect={() => askDelete(user)}
											>
												<Trash2 aria-hidden="true" />
												Delete
											</DropdownMenuItem>
										</DropdownMenuContent>
									</DropdownMenu>
								</div>
							</td>
						</tr>
						{#if expanded === user.id}
							<tr class="bg-muted/30 border-t">
								<td colspan={COLUMNS.length} class="px-3 py-3">
									<div id={`detail-${user.id}`} tabindex="-1">
										<!-- Transfer candidates come from the UNFILTERED set: deriving
											 them from the current page would silently shrink the list of
											 people a project can be handed to down to whoever is on
											 screen. -->
										<UserRowDetail
											{user}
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
					options={PER_PAGE_OPTIONS}
					onvalue={(per) => void navigate({ per: Number(per) })}
				/>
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
