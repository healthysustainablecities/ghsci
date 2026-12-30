<script lang="ts">
	import { debounced } from '#lib/async/debounced.svelte.js';
	import {
		Ban,
		ChevronRight,
		Ellipsis,
		HardDrive,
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
	import { withRecentMfa } from '#lib/admin/recentMfa.svelte.js';
	import {
		COLUMNS,
		DEFAULT_ORDER,
		PER_PAGE_CHOICES,
		RESPONSIVE,
		SORT_LABELS,
		STATUS_LABELS,
		clampPage,
		isUnenrolledAdmin,
		roleLabel,
		roleTitle,
		matches,
		nextUrl,
		pageCount,
		readParams,
		sortRows,
		type UserRow,
		type UserSummary
	} from '#lib/admin/usersTable.js';
	import { saveFile } from '#lib/saveFile.js';
	import { api } from '#lib/api/client.js';
	import {
		adminUsersQuery,
		startUserDeletion,
		sweepStatusQuery,
		useAdminActions
	} from '#lib/admin/usersData.svelte.js';
	import { lastFailure } from '#lib/api/lastFailure.svelte.js';
	import { problemMessage } from '#lib/api/submit.js';
	import { authStore } from '#lib/stores/auth.svelte.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import * as DropdownMenu from '#lib/components/ui/dropdown-menu/index.js';
	import { ConfirmDialog } from '#lib/components/ui/confirm-dialog/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { SearchField } from '#lib/components/ui/search-field/index.js';
	import { Segmented } from '#lib/components/ui/segmented/index.js';
	import { Select } from '#lib/components/ui/select/index.js';
	import { Skeleton } from '#lib/components/ui/skeleton/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { formatBytes, formatDate, formatDateTime, formatTime } from '#lib/utils.js';
	import SortableHeader from '#lib/components/admin/SortableHeader.svelte';
	import UserDeletionProgress from '#lib/components/admin/UserDeletionProgress.svelte';
	import UserStatusBadge from '#lib/components/admin/UserStatusBadge.svelte';
	import UserSummaryCards from '#lib/components/admin/UserSummaryCards.svelte';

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

	const PER_PAGE_OPTIONS = PER_PAGE_CHOICES.map((choice) => ({
		value: String(choice),
		label: String(choice)
	}));

	// `error` carries a failed action's message; a failed LOAD renders from the query.
	const usersQuery = adminUsersQuery();
	const actions = useAdminActions();
	const rows = $derived<UserRow[]>(usersQuery.data?.rows ?? []);
	const summary = $derived<UserSummary | null>(usersQuery.data?.summary ?? null);
	const projectsPartial = $derived(usersQuery.data?.projectsPartial ?? false);
	const truncated = $derived(usersQuery.data?.truncated ?? false);
	const usersFailure = lastFailure(usersQuery);
	const loaded = $derived(usersQuery.data !== undefined);
	const loadError = $derived(
		usersFailure.current ? problemMessage(usersFailure.current, m.admin_users_load_failed()) : null
	);
	let error = $state<string | null>(null);
	let busy = $state<string | null>(null);
	let exporting = $state(false);
	const refreshing = $derived(usersQuery.isFetching);

	// --- storage sweep -----------------------------------------------
	//
	// A byte count is NEVER rendered without its measurement time. The walk that
	// produces it takes minutes, so a figure can easily be weeks old, and an
	// undated number invites reading it as current.
	// Polled only once a sweep has been started from this panel.
	let sweepStarted = $state(false);
	const sweepQuery = sweepStatusQuery(() => sweepStarted);
	const sweep = $derived(sweepQuery.data ?? null);
	const measuredAt = $derived(summary?.storage_measured_at ?? null);

	// The results land in one atomic swap when the sweep finishes, so refresh
	// the table exactly on the running→finished transition.
	let sweepWasRunning = false;
	$effect(() => {
		const running = sweep?.running ?? false;
		if (sweepWasRunning && !running) void actions.refresh();
		sweepWasRunning = running;
	});

	async function startSweep() {
		error = null;
		const { error: err } = await withRecentMfa(() =>
			api.POST('/api/v1/admin/users/usage/refresh', {})
		);
		if (err) {
			error = problemMessage(err, m.admin_storage_start_failed());
			return;
		}
		sweepStarted = true;
		void sweepQuery.refetch();
	}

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
			reset: false,
			replace: true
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
	const announcement = debounced(
		() => {
			if (!loaded) return '';
			const shown = {
				count: filtered.length,
				total: rows.length,
				first,
				last,
				column: SORT_LABELS[params.sort]?.() ?? ''
			};
			return params.order === 'asc'
				? m.admin_users_announce_asc(shown)
				: m.admin_users_announce_desc(shown);
		},
		500,
		''
	);

	// --- loading -----------------------------------------------------

	async function patch(user: UserRow, body: Record<string, string>) {
		error = null;
		busy = user.id;
		error = await actions.patchUser(user.id, body);
		busy = null;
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
		const started = await startUserDeletion(user);
		busy = null;
		if (started.error !== undefined) {
			error = started.error;
			return;
		}
		operations = [...operations, started.operationId];
		await actions.refresh();
	}

	async function finished(operationId: string) {
		operations = operations.filter((id) => id !== operationId);
		await actions.refresh();
	}

	// --- export ------------------------------------------------------

	async function exportCsv() {
		// The ids currently shown, in the order shown, so "current sort order" on
		// the button means what it says. The server formats, escapes and audits;
		// it never re-derives the filter, so there is one implementation of it.
		exporting = true;
		const { data, error: err } = await withRecentMfa(() =>
			api.POST('/api/v1/admin/users/export', {
				body: { user_ids: filtered.map((row) => row.id) },
				parseAs: 'blob'
			})
		);
		exporting = false;
		if (err || !data) {
			error = problemMessage(err, m.admin_users_export_failed());
			return;
		}
		saveFile(data as Blob, 'ghsci-users.csv');
	}
</script>

<!-- `@container`: the column thresholds in COLUMNS are measured against THIS
	 box, not the window. Declared here rather than in the route layout so the
	 panel carries its own query context and behaves the same wherever it is
	 mounted — including in the component tests, which render it directly. -->
<section class="@container space-y-4">
	<h2 class="text-lg font-medium">{m.admin_users()}</h2>

	<UserSummaryCards {summary} onfilter={(patch) => void navigate(patch)} />

	{#if summary && summary.admins_without_totp > 0}
		<!-- Not a statistic. `require_admin` refuses these accounts on every admin
		     route, so each row looks like a working administrator and is not one. -->
		<InlineMessage
			variant="warning"
			title={summary.admins_without_totp === 1
				? m.admin_users_no_totp_one({ count: 1 })
				: m.admin_users_no_totp_many({ count: summary.admins_without_totp })}
			description={m.admin_users_no_totp_description()}
			actionLabel={m.admin_users_show_them()}
			onAction={() => void navigate({ role: 'admin', totp: 'missing' })}
		/>
	{/if}

	{#if summary && summary.deletion_failed > 0}
		<!-- The account is frozen, its data is undeleted and an erasure request is
		     unfulfilled. The fix is one existing call, but only if somebody looks. -->
		<InlineMessage
			variant="warning"
			title={summary.deletion_failed === 1
				? m.admin_users_deletion_failed_one({ count: 1 })
				: m.admin_users_deletion_failed_many({ count: summary.deletion_failed })}
			description={m.admin_users_deletion_failed_description()}
			actionLabel={m.admin_users_show_them()}
			onAction={() => void navigate({ status: 'deletion_failed' })}
		/>
	{/if}

	{#if truncated}
		<InlineMessage
			variant="warning"
			title={m.admin_users_incomplete()}
			description={m.admin_users_incomplete_description()}
		/>
	{/if}

	{#if error}
		<InlineMessage variant="error" title={error} />
	{/if}
	{#if loadError}
		<InlineMessage
			variant="error"
			title={loadError}
			actionLabel={m.try_again()}
			onAction={() => void actions.refresh()}
		/>
	{/if}

	{#each operations as operationId (operationId)}
		<UserDeletionProgress {operationId} onfinished={() => finished(operationId)} />
	{/each}

	<!-- Toolbar. Kept OUTSIDE every {#if} below so the search field is never
	     unmounted mid-typing by a loading or empty branch. -->
	<div class="flex flex-wrap items-center gap-2">
		<SearchField
			class="min-w-56 flex-1"
			bind:value={searchText}
			label={m.admin_users_search()}
			placeholder={m.admin_users_search_placeholder()}
			onkeydown={(event) => {
				if (event.key === 'Escape') searchText = '';
			}}
		/>
		<Segmented
			label={m.admin_role()}
			value={params.role}
			onValueChange={(role) => void navigate({ role })}
			options={[
				{ value: 'all', label: m.admin_users_all_roles() },
				{ value: 'admin', label: m.admin_users_administrators() },
				{ value: 'member', label: m.admin_users_members() }
			]}
		/>
		<Select
			class="w-auto"
			aria-label={m.admin_status()}
			value={params.status}
			options={[
				{ value: 'all', label: m.admin_users_all_statuses() },
				...Object.entries(STATUS_LABELS).map(([value, label]) => ({ value, label: label() }))
			]}
			onvalue={(status) => void navigate({ status })}
		/>
		{#if loaded}
			<span class="text-muted-foreground text-xs">
				{#if filtering}
					{m.admin_users_match({ count: filtered.length, total: rows.length })}
				{:else}
					{rows.length === 1
						? m.admin_users_accounts_one({ count: 1 })
						: m.admin_users_accounts_many({ count: rows.length })}
				{/if}
			</span>
		{/if}
		<Button
			variant="outline"
			size="sm"
			class="ms-auto"
			disabled={exporting || filtered.length === 0}
			onclick={exportCsv}
		>
			{#if exporting}
				{m.admin_users_exporting()}
			{:else}
				{filtered.length === 1
					? m.admin_users_export_one({ count: 1 })
					: m.admin_users_export_many({ count: filtered.length })}
			{/if}
		</Button>
	</div>

	<div class="text-muted-foreground flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
		<span class="inline-flex items-center gap-1.5">
			{#if sweep?.running}
				<Spinner class="text-busy size-3.5" aria-hidden="true" />
				{m.admin_storage_measuring({ done: sweep.accounts_done, total: sweep.accounts_total })}
			{:else if measuredAt}
				<HardDrive class="size-3.5" aria-hidden="true" />
				{m.admin_storage_measured({ date: formatDateTime(measuredAt) })}
			{:else}
				<HardDrive class="size-3.5" aria-hidden="true" />
				{m.admin_storage_not_yet()}
			{/if}
		</span>
		<!-- "all", because there is one deployment-wide sweep and no per-account
			 measure: a row-level "Measure" would lie about its scope. -->
		<Button variant="ghost" size="xs" disabled={sweep?.running} onclick={startSweep}>
			{measuredAt ? m.admin_storage_refresh_all() : m.admin_storage_measure_all()}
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
				{m.admin_users_sorted_by({ column: SORT_LABELS[params.sort]?.() ?? '' })}
				<button
					type="button"
					class="hover:text-accent-foreground -me-0.5 rounded-sm"
					aria-label={m.admin_users_clear_sort()}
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
			title={m.admin_users_counts_unavailable()}
			description={m.admin_users_counts_unavailable_description()}
			actionLabel={m.try_again()}
			onAction={() => void actions.refresh()}
		/>
	{/if}

	<p class="sr-only" role="status" aria-live="polite">{announcement.current}</p>

	{#if loaded || !loadError}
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
			aria-label={m.admin_users_table_label()}
		>
			<table class="w-full text-sm" aria-busy={refreshing && loaded}>
				<caption class="sr-only">
					{filtering
						? m.admin_users_caption_filtered({ count: filtered.length, total: rows.length })
						: m.admin_users_caption({ count: filtered.length, total: rows.length })}
				</caption>
				<thead class="bg-muted/50 text-muted-foreground border-b">
					<tr>
						{#each COLUMNS as column (column.key)}
							{#if column.sortable}
								<SortableHeader
									label={column.label()}
									token={column.token}
									active={params.sort === column.token}
									order={params.order}
									numeric={column.numeric}
									class={column.responsive ?? ''}
									{onsort}
								/>
							{:else}
								<th scope="col" class="px-2.5 py-2 text-right text-2xs font-medium">
									{column.label()}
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
									{m.admin_users_no_match()}
									<button
										class="underline"
										onclick={() =>
											void navigate({ q: '', role: 'all', status: 'all', totp: 'all' })}
									>
										{m.admin_users_clear_filters()}
									</button>
								{:else}
									{m.admin_users_none()}
								{/if}
							</td>
						</tr>
					{:else}
						{#each visible as user (user.id)}
							{const isSelf = $derived(user.id === authStore.user?.id)}
							{const isAdmin = $derived(user.role === 'admin')}
							<tr class="hover:bg-accent border-t transition-colors">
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
											<MailWarning
												class="text-attention-foreground size-3.5 shrink-0"
												aria-hidden="true"
											/>
											<span class="sr-only">{m.admin_users_unverified_email()}</span>
										{/if}
										{#if isSelf}
											<span class="text-muted-foreground shrink-0 text-xs">
												{m.admin_users_you()}
											</span>
										{/if}
									</div>
									{#if user.display_name}
										<div class="text-muted-foreground max-w-[24ch] truncate text-xs">
											{user.display_name}
										</div>
									{/if}
								</th>
								<!-- Icon alone, to save a column's width: the name still reaches
								 assistive tech (`sr-only`) and a pointer (`title`). -->
								<td class="w-px px-2.5 py-2 whitespace-nowrap">
									<!-- The `title` sits on the WRAPPER, not the icon: `title` as an
									 attribute of an <svg> is not a tooltip — SVG wants a <title>
									 child — so on the lucide component it would render and do
									 nothing. -->
									<span class="inline-flex" title={roleTitle(user)}>
										{#if isUnenrolledAdmin(user)}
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
										? m.admin_storage_measured_on({
												date: formatDateTime(user.usage.storage_measured_at)
											})
										: m.measure_none()}
								>
									<!-- Never `0 B` for an unmeasured account: it may hold gigabytes
									 nobody has walked yet, and a confident zero is a worse answer
									 than an absent one. -->
									{formatBytes(user.usage.storage_bytes)}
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
											<span class="text-2xs opacity-80">{formatTime(user.last_login_at)}</span>
										{/if}
									</span>
								</td>
								<!-- `w-px`: the actions column takes the width
								 of its control, and the slack goes to Account, which is the column
								 that actually has something long to show. -->
								<td class="w-px py-2 pr-2 pl-1">
									<div class="flex justify-end gap-0.5">
										<!-- The address is a link too, but does not look like one until you
										 are over it. -->
										<a
											href={`/admin/users/${user.id}${page.url.search}`}
											aria-label={m.admin_users_open_named({ email: user.email })}
											title={m.admin_users_open()}
											class="text-muted-foreground hover:bg-accent hover:text-accent-foreground focus-visible:ring-ring inline-flex size-7 items-center justify-center rounded-md outline-hidden focus-visible:ring-2"
										>
											<ChevronRight class="size-4" aria-hidden="true" />
										</a>
										<!-- One menu: side by side, the three buttons squeeze every other
										 column until it wraps. -->
										<DropdownMenu.Root>
											<DropdownMenu.Trigger
												class="text-muted-foreground"
												aria-label={m.admin_users_actions_for({ email: user.email })}
											>
												<Ellipsis aria-hidden="true" />
											</DropdownMenu.Trigger>
											<DropdownMenu.Content>
												<DropdownMenu.Item
													disabled={busy === user.id || isSelf}
													onSelect={() =>
														patch(user, {
															status: user.status === 'active' ? 'disabled' : 'active'
														})}
												>
													{#if user.status === 'active'}
														<Ban aria-hidden="true" />
														{m.admin_users_disable()}
													{:else}
														<Power aria-hidden="true" />
														{m.admin_users_enable()}
													{/if}
												</DropdownMenu.Item>
												<DropdownMenu.Item
													disabled={busy === user.id || isSelf}
													onSelect={() => patch(user, { role: isAdmin ? 'member' : 'admin' })}
												>
													{#if isAdmin}
														<ShieldMinus aria-hidden="true" />
														{m.admin_users_demote()}
													{:else}
														<ShieldPlus aria-hidden="true" />
														{m.admin_users_promote()}
													{/if}
												</DropdownMenu.Item>
												<DropdownMenu.Item
													variant="destructive"
													disabled={busy === user.id || isSelf}
													onSelect={() => askDelete(user)}
												>
													<Trash2 aria-hidden="true" />
													{m.confirm_delete()}
												</DropdownMenu.Item>
											</DropdownMenu.Content>
										</DropdownMenu.Root>
									</div>
								</td>
							</tr>
						{/each}
					{/if}
				</tbody>
			</table>
		</div>
	{/if}

	{#if loaded && filtered.length > 0}
		<nav
			class="flex items-center justify-between gap-3 text-sm"
			aria-label={m.admin_users_pagination()}
		>
			<span class="text-muted-foreground text-xs">
				{m.admin_users_range({ first, last, total: filtered.length })}
			</span>
			<div class="flex items-center gap-2">
				<label class="text-muted-foreground text-xs" for="user-per">
					{m.admin_users_per_page()}
				</label>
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
					{m.admin_users_previous()}
				</Button>
				<span class="text-muted-foreground text-xs">
					{m.admin_users_page({ page: currentPage, pages })}
				</span>
				<Button
					variant="outline"
					size="sm"
					disabled={currentPage >= pages}
					onclick={() => void navigate({ page: currentPage + 1 })}
				>
					{m.admin_users_next()}
				</Button>
			</div>
		</nav>
	{/if}
</section>

<ConfirmDialog
	bind:open={confirmOpen}
	title={m.admin_user_delete_confirm_title({ email: target?.email ?? '' })}
	description={m.admin_user_delete_warning()}
	confirmLabel={m.admin_user_delete()}
	requireText={target?.email ?? ''}
	onconfirm={confirmDelete}
/>
