<script lang="ts">
	// One account state, rendered identically in the table and on the detail page
	// — an account that is amber in the row must not be grey on the page it opens.
	//
	// The icon is redundant with the label ON PURPOSE: colour alone fails WCAG
	// 1.4.1, and these four states are the only thing in the row that decides
	// whether an administrator acts.
	import { CircleCheck, CircleSlash, TriangleAlert } from '@lucide/svelte';
	import {
		STATUS_LABELS,
		STATUS_VARIANTS,
		displayStatus,
		type UserRow
	} from '#lib/admin/usersTable.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';

	let { user }: { user: UserRow } = $props();

	const state = $derived(displayStatus(user));
</script>

<Badge variant={STATUS_VARIANTS[state] ?? 'outline'}>
	{#if state === 'active'}
		<CircleCheck aria-hidden="true" />
	{:else if state === 'disabled'}
		<CircleSlash aria-hidden="true" />
	{:else if state === 'deleting'}
		<Spinner aria-hidden="true" />
	{:else}
		<TriangleAlert aria-hidden="true" />
	{/if}
	{STATUS_LABELS[state]?.() ?? state}
</Badge>
