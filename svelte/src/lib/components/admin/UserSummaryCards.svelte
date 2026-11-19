<script lang="ts">
	import type { Component } from 'svelte';
	import { CircleSlash, FolderOpen, HardDrive, ShieldCheck, Users } from '@lucide/svelte';
	import type { UserSummary } from '#lib/admin/usersTable.js';
	import { formatBytes } from '#lib/utils.js';

	// Always GLOBAL and unfiltered — labelled as such, because four numbers over
	// a filtered table otherwise look like they contradict it. The table's own
	// readout says "12 of 87 users match".
	//
	// `admins_without_totp` and `deletion_failed` are deliberately NOT tiles:
	// they are alerts, and they render as banners in the panel above this.

	let {
		summary,
		onfilter
	}: {
		summary: UserSummary | null;
		onfilter: (patch: Record<string, string>) => void;
	} = $props();

	type Tile = {
		label: string;
		value: string;
		note: string;
		patch: Record<string, string>;
		hint: string;
		/** Purely decorative — every tile's meaning is already in its label, so
		 *  the icon is `aria-hidden` and carries no information of its own. */
		icon: Component;
	};

	// A function with an annotated return type, not an inline literal: a
	// ternary over heterogeneous object literals makes TypeScript widen each
	// branch with `prop?: undefined`, which then fails the Record index
	// signature even though every object satisfies Tile. Contextual typing
	// from the return annotation avoids the widening rather than casting it away.
	function buildTiles(s: UserSummary): Tile[] {
		return [
			{
				label: 'Users',
				value: String(s.total),
				note: s.total_new_30d > 0 ? `+${s.total_new_30d} in 30 days` : '',
				patch: { q: '', role: 'all', status: 'all', totp: 'all' },
				hint: 'Clear all filters',
				icon: Users
			},
			{
				label: 'Administrators',
				value: String(s.admins),
				note: '',
				patch: { role: 'admin' },
				hint: 'Show administrators',
				icon: ShieldCheck
			},
			{
				label: 'Disabled',
				value: String(s.disabled),
				note: '',
				patch: { status: 'disabled' },
				hint: 'Show disabled accounts',
				icon: CircleSlash
			},
			{
				label: 'Projects',
				value: s.projects_owned === null ? '—' : String(s.projects_owned),
				note:
					s.projects_unattributed && s.projects_unattributed > 0
						? `${s.projects_unattributed} with no owner`
						: '',
				// A sort, not a filter: "which accounts hold the most" is the
				// question, and there is nothing to filter projects down to.
				patch: { sort: 'projects', order: 'desc' },
				hint: 'Sort by projects owned',
				icon: FolderOpen
			},
			{
				label: 'Storage',
				// Em dash until a sweep has run: nobody has measured, which is not
				// the same as nobody holding anything.
				value: s.storage_bytes === null ? '—' : formatBytes(s.storage_bytes),
				// The sum of MEASURED accounts only — unowned projects and legacy
				// flat uploads belong to nobody and are counted by System > Storage.
				note: s.storage_bytes === null ? 'not measured' : 'measured accounts only',
				patch: { sort: 'storage', order: 'desc' },
				hint: 'Sort by storage used',
				icon: HardDrive
			}
		];
	}

	// Tolerates a missing summary rather than rendering NaN: a cached bundle can
	// outlive the API that fed it by up to the asset retention window.
	const tiles = $derived(summary === null ? [] : buildTiles(summary));
</script>

{#if tiles.length > 0}
	<div>
		<h3 class="text-muted-foreground mb-2 text-xs font-medium">
			Across all accounts
			<span class="sr-only">— these totals ignore the filters below</span>
		</h3>
		<div class="grid grid-cols-2 gap-2 lg:grid-cols-5">
			{#each tiles as tile (tile.label)}
				{@const Icon = tile.icon}
				<button
					type="button"
					title={tile.hint}
					class="group bg-card hover:border-ring focus-visible:ring-ring rounded-lg border px-3 py-2.5 text-left transition-colors outline-hidden focus-visible:ring-2"
					onclick={() => onfilter(tile.patch)}
				>
					<div class="text-muted-foreground flex items-center gap-1.5 text-xs font-medium">
						<Icon class="size-3.5" aria-hidden="true" />
						{tile.label}
					</div>
					<div class="mt-0.5 text-xl font-semibold tabular-nums">{tile.value}</div>
					<div class="text-muted-foreground h-4 truncate text-xs">{tile.note}</div>
				</button>
			{/each}
		</div>
	</div>
{/if}
