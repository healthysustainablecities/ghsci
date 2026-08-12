<script lang="ts">
	// What the table holds back — and ONLY that. Opened from the row's disclosure,
	// in the flow of the table so the accounts either side stay visible while it
	// is read. That is the drawer's whole job; anything the row or the account
	// page already answers does not belong here.
	//
	// It used to be a two-column grid of eight facts plus a full transfer table,
	// about 465px tall. Three of those facts (storage, last login, the project
	// count) were repeated from the row directly above it, and a fourth (email
	// verified) is already flagged in the row by the ⚠ beside the address. So it
	// restated the row in half a screen.
	//
	// What is left is the four things neither the row nor the badge shows, on one
	// line with no headings — at this size a heading costs more than the facts
	// under it — plus the project NAMES, which stay because deleting an account
	// from this row destroys them and the confirmation only says "every project it
	// owns" without naming any. Transfer does not stay: it is an irreversible
	// change of ownership and it lives on the account page, which the address in
	// the row already links to.
	//
	// Every figure comes from the row the panel ALREADY has, so there is no fetch
	// on open and the drawer is instant. The storage breakdown and the sign-in
	// method need `GET /admin/users/{user_id}` and live on the account page,
	// which exists to hold them.
	import type { UserRow } from '$lib/admin/usersTable';
	import { formatDateTime } from '$lib/utils';
	import UserProjects from '$lib/components/admin/UserProjects.svelte';

	let { user }: { user: UserRow } = $props();

	// `null` is NOT zero anywhere in here: it means the scan was skipped or the
	// sweep has not run, and an em dash is the honest answer where a confident
	// zero would be a wrong one.
	const facts = $derived([
		{
			label: 'Workflow runs',
			value: user.usage.workflow_runs === null ? '—' : String(user.usage.workflow_runs),
			hint: 'Runs on projects that still exist. Deleting a project removes its run history.'
		},
		{ label: 'Last run', value: formatDateTime(user.usage.last_run_at), hint: '' },
		{ label: 'Joined', value: formatDateTime(user.created_at), hint: '' },
		{
			// Kept even though the row flags admins without TOTP: that badge only
			// speaks for administrators, so for everyone else this is the only place
			// enrolment is stated.
			label: 'Two-factor',
			value: user.totp_confirmed ? 'Enrolled' : 'Not enrolled',
			hint:
				user.role === 'admin' && !user.totp_confirmed
					? 'Every admin route refuses this account until TOTP is enrolled.'
					: ''
		}
	]);
</script>

<!-- `gap-x-6` with a smaller `gap-y`: on a narrow window the line wraps, and the
	 pairs have to stay closer to each other vertically than they are horizontally
	 or the wrapped rows read as columns. -->
<div class="space-y-1">
	<div class="flex flex-wrap items-baseline gap-x-6 gap-y-1 text-sm">
		{#each facts as fact (fact.label)}
			<div class="flex items-baseline gap-2">
				<span class="text-muted-foreground">{fact.label}</span>
				<span class="tabular-nums" title={fact.hint}>{fact.value}</span>
			</div>
		{/each}
	</div>

	{#if user.usage.projects_owned !== 0}
		<div class="flex flex-wrap items-baseline gap-x-2 gap-y-1 text-sm">
			<span class="text-muted-foreground">Projects</span>
			<UserProjects userId={user.id} compact />
		</div>
	{/if}
</div>
