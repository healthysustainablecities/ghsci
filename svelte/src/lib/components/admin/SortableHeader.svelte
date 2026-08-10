<script lang="ts">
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
	const nextOrder = $derived(active && order === 'asc' ? 'descending' : 'ascending');
</script>

<th
	scope="col"
	aria-sort={active ? direction : undefined}
	class="px-3 py-2 font-medium {numeric ? 'text-right' : 'text-left'} {className}"
>
	<button
		type="button"
		class="hover:text-foreground focus-visible:ring-ring/50 inline-flex items-center gap-1 rounded-sm outline-none focus-visible:ring-2"
		aria-label={`Sort by ${label}, ${nextOrder}`}
		onclick={() => onsort(token)}
	>
		{label}
		<span aria-hidden="true" class={active ? '' : 'opacity-0'}>
			{order === 'asc' ? '↑' : '↓'}
		</span>
	</button>
</th>
