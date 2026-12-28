<script lang="ts">
	import * as m from '#lib/paraglide/messages.js';

	// `aria-sort` belongs on the ELEMENT WITH THE columnheader ROLE — the <th> —
	// and nowhere else. On the inner <button> every screen reader ignores it, so
	// the table would read as unsorted while visibly sorted.

	let {
		label,
		token,
		active,
		order,
		numeric = false,
		class: className = '',
		onsort
	}: {
		label: string;
		token: string;
		active: boolean;
		order: string;
		numeric?: boolean;
		class?: string;
		onsort: (token: string) => void;
	} = $props();

	const direction = $derived(order === 'asc' ? 'ascending' : 'descending');
	// The button's accessible name states the ACTION, not just the column: "Role"
	// alone tells a screen-reader user nothing about what activating it does, or
	// which way it will go.
	const nextOrder = $derived(
		active && order === 'asc'
			? m.admin_users_sort_desc({ column: label })
			: m.admin_users_sort_asc({ column: label })
	);
</script>

<th
	scope="col"
	aria-sort={active ? direction : undefined}
	class="px-2.5 py-2 text-2xs font-medium whitespace-nowrap {numeric
		? 'text-right'
		: 'text-left'} {className}"
>
	<button
		type="button"
		class="hover:text-foreground focus-visible:ring-ring inline-flex items-center gap-1 rounded-sm outline-hidden focus-visible:ring-2 {active
			? 'text-foreground'
			: ''} {numeric ? 'flex-row-reverse' : ''}"
		aria-label={nextOrder}
		onclick={() => onsort(token)}
	>
		{label}
		<!-- The caret holds its space when inactive (`opacity-0`, not hidden) so
		     nothing reflows on sort — and it sits on the INSIDE edge of a numeric
		     column, between the label and the digits it orders. -->
		<span aria-hidden="true" class="text-2xs {active ? '' : 'opacity-0'}">
			{order === 'asc' ? '▲' : '▼'}
		</span>
	</button>
</th>
