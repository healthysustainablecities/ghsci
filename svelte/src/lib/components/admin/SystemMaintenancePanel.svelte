<script lang="ts">
	import { goto } from '$app/navigation';
	import { withRecentMfa } from '#lib/admin/recentMfa.svelte.js';
	import { api } from '#lib/api/client.js';
	import { queryKeys } from '#lib/api/queryKeys.js';
	import type { components } from '#lib/api/schema.js';
	import { problemMessage } from '#lib/api/submit.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Card } from '#lib/components/ui/card/index.js';
	import ConfirmedActionDialog from '#lib/components/ui/confirm-dialog/ConfirmedActionDialog.svelte';
	import { ConfirmedAction } from '#lib/components/ui/confirm-dialog/confirmedAction.svelte.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import ActionRow from '#lib/components/settings/ActionRow.svelte';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { resetAllClientState } from '#lib/stores/resetAll.js';
	import { formatBytes } from '#lib/utils.js';
	import { useQueryClient } from '@tanstack/svelte-query';
	import { Database, RefreshCw, Trash2 } from '@lucide/svelte';
	import { onMount } from 'svelte';
	import { toast } from 'svelte-sonner';

	type StorageUsage = components['schemas']['StorageUsage'];

	const queryClient = useQueryClient();
	let usage = $state<StorageUsage | null>(null);
	let usageLoading = $state(false);
	const action = new ConfirmedAction();
	let listing = $state(false);

	const bytesOf = (key: string) => usage?.categories.find((item) => item.key === key)?.bytes ?? 0;
	const downloadsBytes = $derived(bytesOf('downloads'));
	const scratchBytes = $derived(bytesOf('scratch'));

	async function loadUsage() {
		usageLoading = true;
		const { data, error } = await api.GET('/api/v1/system/storage');
		usageLoading = false;
		if (error) {
			action.error = problemMessage(error, 'Could not load storage usage.');
			return;
		}
		usage = data ?? null;
	}

	onMount(loadUsage);

	/** How many projects the Clear downloads warning names before "and N more". */
	const LISTED_PROJECTS = 5;

	function namesOf(projects: { name: string }[]): string {
		const shown = projects.slice(0, LISTED_PROJECTS).map((project) => project.name);
		const more = projects.length - shown.length;
		return more > 0 ? `${shown.join(', ')} and ${more} more` : shown.join(', ');
	}

	async function clearDownloads() {
		// Projects reading a source its provider replaces in place may not
		// download the same copy again: they move on only through the update check.
		// The dialog opens whatever the list does: it only warns. While the list
		// loads, the button stays focusable (aria-disabled), so focus stays on it.
		if (listing) return;
		listing = true;
		let stuck: string;
		try {
			const { data: pinned, error } = await api.GET('/api/v1/system/cache/pinned-projects');
			if (error) throw error;
			stuck = pinned?.length
				? ` These projects may need Check for source updates before they can run again: ${namesOf(pinned)}.`
				: '';
		} catch {
			stuck = ' The projects that may need Check for source updates could not be listed.';
		} finally {
			listing = false;
		}
		action.ask({
			title: 'Clear downloaded sources?',
			description: `Removes cached OSM extracts, population rasters, GTFS and geocoding downloads shared by all projects. The next analysis that needs them downloads them again. This cannot be undone.${stuck}`,
			confirmLabel: 'Clear downloads',
			run: async () => {
				const { error } = await withRecentMfa(() => api.DELETE('/api/v1/system/cache'));
				if (error) throw new Error(problemMessage(error, 'Could not clear downloads.'));
				action.notice = 'Downloaded sources cleared.';
				await loadUsage();
			}
		});
	}

	function clearScratch() {
		action.ask({
			title: 'Clear temporary files?',
			description:
				'Removes orphaned run-staging directories and worker logs. Project data is not affected.',
			confirmLabel: 'Clear temporary files',
			run: async () => {
				const { error } = await withRecentMfa(() => api.DELETE('/api/v1/system/scratch'));
				if (error) throw new Error(problemMessage(error, 'Could not clear temporary files.'));
				action.notice = 'Temporary files cleared.';
				await loadUsage();
			}
		});
	}

	function deleteAllResults() {
		action.ask({
			title: 'Delete all indicator results?',
			description:
				'Removes computed indicator results from every project while keeping project configuration and prepared data. This cannot be undone.',
			confirmLabel: 'Delete all results',
			requireText: 'DELETE ALL RESULTS',
			run: async () => {
				const { error } = await withRecentMfa(() => api.DELETE('/api/v1/system/indicator-results'));
				if (error) throw new Error(problemMessage(error, 'Could not delete indicator results.'));
				await queryClient.invalidateQueries({ queryKey: queryKeys.projectIndicatorsAll() });
				await queryClient.invalidateQueries({ queryKey: queryKeys.layersAll() });
				action.notice = 'Indicator results deleted from every project.';
				await loadUsage();
			}
		});
	}

	function factoryReset() {
		action.ask({
			title: 'Factory reset — delete everything?',
			description:
				'Permanently deletes every project and all caches, downloads, uploads, staging, and lineage data. Accounts and packaged templates are retained. This cannot be undone.',
			confirmLabel: 'Delete everything',
			requireText: 'DELETE EVERYTHING',
			run: async () => {
				const { error } = await withRecentMfa(() =>
					api.POST('/api/v1/system/reset', { body: { confirm: 'DELETE EVERYTHING' } })
				);
				if (error) throw new Error(problemMessage(error, 'Could not complete the factory reset.'));

				// Every live project reference became invalid at the same instant.
				resetAllClientState(queryClient);
				toast.success('System reset to an empty state.');
				await goto('/');
			}
		});
	}
</script>

<div class="max-w-3xl space-y-6">
	<header class="space-y-1">
		<h2 class="text-xl font-semibold tracking-tight">System maintenance</h2>
		<p class="text-muted-foreground text-sm">
			Manage deployment-wide storage and data. These controls do not depend on an open project.
		</p>
	</header>

	{#if action.error}
		<InlineMessage variant="error" title={action.error} />
	{/if}
	{#if action.notice}
		<InlineMessage variant="success" title={action.notice} />
	{/if}

	<Card>
		<div class="flex items-center justify-between gap-4">
			<h3 class="flex items-center gap-2 text-base font-semibold tracking-tight">
				<Database class="size-4" aria-hidden="true" /> Storage usage
			</h3>
			<Button
				variant="outline"
				size="sm"
				onclick={loadUsage}
				disabled={usageLoading || action.busy}
			>
				{#if usageLoading}
					<Spinner class="size-4" aria-hidden="true" />
				{:else}
					<RefreshCw class="size-4" aria-hidden="true" />
				{/if}
				Refresh
			</Button>
		</div>
		{#if usage && usage.categories.length > 0}
			<dl class="divide-border divide-y text-sm">
				{#each usage.categories as category (category.key)}
					<div class="flex items-center justify-between py-2">
						<dt class="text-muted-foreground">{category.label}</dt>
						<dd class="font-mono">{formatBytes(category.bytes)}</dd>
					</div>
				{/each}
				<div class="flex items-center justify-between py-2 font-semibold">
					<dt>Total</dt>
					<dd class="font-mono">
						{usage.total_bytes === null ? '—' : formatBytes(usage.total_bytes)}
					</dd>
				</div>
			</dl>
			{#each usage.warnings as warning (warning)}
				<p class="text-destructive text-xs">{warning}</p>
			{/each}
		{:else if !usageLoading}
			<p class="text-muted-foreground text-sm">Storage usage is unavailable.</p>
		{/if}
	</Card>

	<Card class="space-y-5">
		<h3 class="border-b pb-2 text-base font-semibold tracking-tight">Reclaim space</h3>
		<ActionRow
			title="Downloaded sources"
			description="Clear shared OSM, population, GTFS, and geocoding downloads."
			note={downloadsBytes === 0 ? 'Nothing to clear.' : undefined}
		>
			<Button
				variant="outline"
				size="sm"
				onclick={() => void clearDownloads()}
				disabled={action.busy || downloadsBytes === 0}
				aria-disabled={listing}
			>
				<Trash2 class="size-4" aria-hidden="true" /> Clear
			</Button>
		</ActionRow>
		<ActionRow
			title="Temporary files"
			description="Clear orphaned staging directories and worker logs."
			note={scratchBytes === 0 ? 'Nothing to clear.' : undefined}
		>
			<Button
				variant="outline"
				size="sm"
				onclick={clearScratch}
				disabled={action.busy || scratchBytes === 0}
			>
				<Trash2 class="size-4" aria-hidden="true" /> Clear
			</Button>
		</ActionRow>
	</Card>

	<section class="border-destructive/40 space-y-5 rounded-xl border p-6">
		<h3
			class="text-destructive border-destructive/30 border-b pb-2 text-base font-semibold tracking-tight"
		>
			Danger zone
		</h3>
		<ActionRow
			title="Delete all indicator results"
			description="Remove results from every project while retaining prepared data and configuration."
		>
			<Button variant="destructive" size="sm" onclick={deleteAllResults} disabled={action.busy}>
				<Trash2 class="size-4" aria-hidden="true" /> Delete results
			</Button>
		</ActionRow>
		<ActionRow
			title="Factory reset"
			description="Delete every project and all deployment data. Accounts and packaged templates remain."
			class="border-destructive/20 border-t pt-5"
		>
			<Button variant="destructive" size="sm" onclick={factoryReset} disabled={action.busy}>
				<Trash2 class="size-4" aria-hidden="true" /> Delete everything
			</Button>
		</ActionRow>
	</section>
</div>

<ConfirmedActionDialog {action} />
