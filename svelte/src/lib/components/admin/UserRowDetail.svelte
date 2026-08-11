<script lang="ts">
	// What the table holds back. Opened from the row's disclosure, in the flow of
	// the table so the accounts either side stay visible while it is read.
	//
	// Every figure here comes from the row the panel ALREADY has — no fetch on
	// open, so the drawer is instant. The one exception is the project list,
	// which `UserProjects` loads itself because it also transfers ownership.
	//
	// Deliberately NOT here: the storage breakdown and the sign-in method. Both
	// need `GET /admin/users/{user_id}`, and a drawer that fires a request per
	// expansion is the per-keystroke scan problem in another costume. They live
	// on the account page, which is one click away and exists to hold them.
	import type { UserRow } from '$lib/admin/usersTable';
	import { formatBytes, formatDateTime } from '$lib/utils';
	import UserProjects from '$lib/components/admin/UserProjects.svelte';

	type Candidate = { id: string; email: string };

	let { user, candidates }: { user: UserRow; candidates: Candidate[] } = $props();

	// `null` is NOT zero anywhere in here: it means the scan was skipped or the
	// sweep has not run, and an em dash is the honest answer where a confident
	// zero would be a wrong one.
	const activity = $derived([
		{
			label: 'Workflow runs',
			value: user.usage.workflow_runs === null ? '—' : String(user.usage.workflow_runs),
			hint: 'Runs on projects that still exist. Deleting a project removes its run history.'
		},
		{ label: 'Last run', value: formatDateTime(user.usage.last_run_at), hint: '' },
		{ label: 'Joined', value: formatDateTime(user.created_at), hint: '' },
		{ label: 'Last login', value: formatDateTime(user.last_login_at), hint: '' }
	]);

	const account = $derived([
		{
			label: 'Storage',
			value:
				user.usage.storage_bytes === null ? 'Not measured' : formatBytes(user.usage.storage_bytes),
			hint: user.usage.storage_measured_at
				? `Measured ${formatDateTime(user.usage.storage_measured_at)}`
				: 'No sweep has measured this account yet.'
		},
		{
			label: 'Two-factor',
			value: user.totp_confirmed ? 'Enrolled' : 'Not enrolled',
			hint:
				user.role === 'admin' && !user.totp_confirmed
					? 'Every admin route refuses this account until TOTP is enrolled.'
					: ''
		},
		{
			label: 'Email',
			value: user.email_verified ? 'Verified' : 'Unverified',
			hint: ''
		}
	]);
</script>

<!-- Facts in columns, then projects across the full width beneath them. The
	 project list is a LIST — rows of name, codename and a transfer control — so
	 it reads badly in a third of the width, and it is the part that grows: two
	 short `<dl>`s are a fixed height, twelve projects are not. -->
<div class="space-y-5">
	<div class="grid gap-x-10 gap-y-5 sm:grid-cols-2">
		<div>
			<h4 class="text-muted-foreground mb-2 text-[11px] font-semibold tracking-wide uppercase">
				Activity
			</h4>
			<dl class="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
				{#each activity as item (item.label)}
					<dt class="text-muted-foreground">{item.label}</dt>
					<dd class="tabular-nums" title={item.hint}>{item.value}</dd>
				{/each}
			</dl>
		</div>

		<div>
			<h4 class="text-muted-foreground mb-2 text-[11px] font-semibold tracking-wide uppercase">
				Account
			</h4>
			<dl class="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
				{#each account as item (item.label)}
					<dt class="text-muted-foreground">{item.label}</dt>
					<dd class="tabular-nums" title={item.hint}>{item.value}</dd>
				{/each}
			</dl>
		</div>
	</div>

	<div>
		<h4 class="text-muted-foreground mb-2 text-[11px] font-semibold tracking-wide uppercase">
			Projects{user.usage.projects_owned === null ? '' : ` (${user.usage.projects_owned})`}
		</h4>
		<UserProjects userId={user.id} {candidates} />
	</div>
</div>
