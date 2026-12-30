<script lang="ts">
	import type { Component } from 'svelte';
	import { CircleSlash, FolderOpen, HardDrive, ShieldCheck, Users } from '@lucide/svelte';
	import type { UserSummary } from '#lib/admin/usersTable.js';
	import * as m from '#lib/paraglide/messages.js';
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

	function buildTiles(s: UserSummary): Tile[] {
		return [
			{
				label: m.admin_users(),
				value: String(s.total),
				note: s.total_new_30d > 0 ? m.admin_users_new({ count: s.total_new_30d }) : '',
				patch: { q: '', role: 'all', status: 'all', totp: 'all' },
				hint: m.admin_users_clear_all_hint(),
				icon: Users
			},
			{
				label: m.admin_users_administrators(),
				value: String(s.admins),
				note: '',
				patch: { role: 'admin' },
				hint: m.admin_users_admins_hint(),
				icon: ShieldCheck
			},
			{
				label: m.admin_users_disabled_tile(),
				value: String(s.disabled),
				note: '',
				patch: { status: 'disabled' },
				hint: m.admin_users_disabled_hint(),
				icon: CircleSlash
			},
			{
				label: m.admin_projects(),
				value: String(s.projects_owned ?? '—'),
				note: s.projects_unattributed
					? m.admin_users_no_owner({ count: s.projects_unattributed })
					: '',
				// A sort, not a filter: "which accounts hold the most" is the
				// question, and there is nothing to filter projects down to.
				patch: { sort: 'projects', order: 'desc' },
				hint: m.admin_users_projects_hint(),
				icon: FolderOpen
			},
			{
				label: m.admin_storage(),
				// Em dash until a sweep has run: nobody has measured, which is not
				// the same as nobody holding anything.
				value: formatBytes(s.storage_bytes),
				// The sum of MEASURED accounts only — unowned projects and legacy
				// flat uploads belong to nobody and are counted by System > Storage.
				note: s.storage_bytes === null ? m.measure_none() : m.admin_users_measured_only(),
				patch: { sort: 'storage', order: 'desc' },
				hint: m.admin_users_storage_hint(),
				icon: HardDrive
			}
		];
	}
</script>

{#if summary}
	<div>
		<h3 class="text-muted-foreground mb-2 text-xs font-medium">
			{m.admin_users_across()}
			<span class="sr-only">{m.admin_users_across_note()}</span>
		</h3>
		<div class="grid grid-cols-2 gap-2 lg:grid-cols-5">
			{#each buildTiles(summary) as tile (tile.label)}
				{const Icon = $derived(tile.icon)}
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
